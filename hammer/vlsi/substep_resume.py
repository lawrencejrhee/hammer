"""
Automatic sub-step resume for partial tool runs.

Genus and innovus write a checkpoint database at every step boundary
(``write_db pre_<step>``) as the generated script executes. Upstream hammer
can resume from one, but only when the user diagnoses which step failed and
passes ``--from_step`` by hand. This module automates that: when a stage is
about to run and the previous attempt died partway (or was stopped with
``--to_step``), pick the newest checkpoint the tool CONFIRMED writing, check
the inputs haven't changed since that attempt, and resume from there instead
of starting over.

Trust rules, in order:

  * A checkpoint counts only if the tool's log confirms the write finished
    (genus prints "Finished exporting design database to file 'pre_X'"), the
    file is still on disk, and it has not been modified since that log was
    last written. Newest confirmed wins, not newest mtime, so a write the
    tool died inside of is never trusted.
  * The marker file's stage key (the same config+RTL fingerprint the PD cache
    uses) must match the current inputs. A mismatch means the checkpoints
    describe a different design state: the run starts from scratch. When the
    key cannot be computed or the marker file cannot be opened, nothing is
    resumed.
  * No checkpoint is deleted, so a rundir can hold checkpoints of other inputs
    and of people. Only those count that the last attempt wrote, and those up to
    its start step that attempts with the same stage key wrote before: the
    marker describes what the rundir held when the attempt began and the
    checkpoints that its tool had written when it ended. Files are compared
    with that description (times and sizes), never with the clock.
  * After a resumed run that left no later checkpoint to go on from, the next
    attempt starts at the first step. A database does not hold what the Tcl of
    an earlier step set, so only a full run may get past the failing step. A
    resumed run that was killed or interrupted is repeated once before that.

Explicit flow control (``--from_step`` and friends) and ``--force`` always
win over auto-resume. Gate with ``vlsi.substep_resume.enabled`` or
``HAMMER_SUBSTEP_RESUME=0`` (default on).
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shutil
import stat
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from hammer.vlsi import legacy_hammer
from hammer.vlsi.hooks import HookLocation

MARKER_NAME = ".substep_resume.json"
ENABLE_ENV_VAR = "HAMMER_SUBSTEP_RESUME"
ENABLE_SETTING_KEY = "vlsi.substep_resume.enabled"
DB_ENABLE_ENV_VAR = "HAMMER_DB_CHECKPOINTS"
DB_ENABLE_SETTING_KEY = "vlsi.substep_resume.db_checkpoints"

# Tool-confirmed checkpoint write, per tool log.
#   genus prints an explicit completion line per export.
#   innovus prints when a write STARTS, to pre_<step>.tmp when it replaces
#   an older pre_<step>; completion is inferred (see
#   confirmed_checkpoints): a later write starting means the earlier one
#   finished, and the newest write is trusted only if the `latest` symlink
#   (repointed by the script right after write_db returns) points at it, or
#   at the post_<step> that ends a run which was told to stop.
_CONFIRM_RE = {
    "genus.log": re.compile(r"Finished exporting design database to file 'pre_([A-Za-z0-9_]+)'"),
    "innovus.log": re.compile(r"Writing Binary DB to pre_([A-Za-z0-9_]+)(?:\.tmp)?/"),
}
_INFER_COMPLETION = {"innovus.log"}

# Latest step a resume may start from, per tool. Both genus and innovus
# fill_outputs require write_regs and the write steps after it to have run in
# the current invocation (ran_write_regs / ran_write_design / ran_write_ilm),
# so a later resume would finish the tool but fail hammer's bookkeeping. The
# steps from write_regs on are cheap.
_RESUME_CEILING = {
    "genus.log": "write_regs",
    "innovus.log": "write_regs",
}


def is_enabled(driver: Optional[Any] = None) -> bool:
    """True unless switched off by env var, config or build_system hammer. Defaults to on."""
    if legacy_hammer.is_legacy_hammer(driver):
        return False
    env = os.environ.get(ENABLE_ENV_VAR)
    if env is not None:
        return env.strip().lower() not in ("", "0", "false", "no", "off")
    if driver is not None:
        from hammer.vlsi import sledge_settings
        return sledge_settings.flag(driver, ENABLE_SETTING_KEY, True)
    return True


def _newest_log(rundir: str, log_name: str) -> Optional[str]:
    """The most recent tool log, accounting for Cadence-style rotation
    (genus.log, genus.log1, genus.log2, ...)."""
    cands = glob.glob(os.path.join(glob.escape(rundir), log_name + "*"))
    cands = [c for c in cands if re.fullmatch(re.escape(log_name) + r"\d*", os.path.basename(c))]
    if not cands:
        return None
    return max(cands, key=os.path.getmtime)


def _checkpoint_present(rundir: str, step: str) -> bool:
    """A checkpoint exists with content: a non-empty file (genus writes a
    single db file) or a non-empty directory (innovus writes a db dir)."""
    p = os.path.join(rundir, "pre_" + step)
    try:
        if os.path.isdir(p):
            return bool(os.listdir(p))
        return os.path.getsize(p) > 0
    except OSError:
        return False


def confirmed_checkpoints(rundir: str, log_name: str = "genus.log", only_log: Optional[str] = None,
                          old_latest: Optional[List[Any]] = None) -> List[str]:
    """Step names whose pre_<step> checkpoint the tool confirmed writing, in
    log order, filtered to checkpoints still present with content.

    For tools that only announce the START of a db write (innovus), completion
    is inferred: every write except the last is complete because a later write
    began after it; the last one counts only if the `latest` symlink points at
    it, since the generated script repoints `latest` immediately after
    write_db returns, or at post_<step>, which it writes at its end.

    Confirmations are collected across ALL log rotations, not just the newest:
    a resume attempt that dies loading its checkpoint confirms nothing in its
    own log, but the checkpoints proven by earlier attempts are still on disk
    and still valid (own_checkpoints leaves out those of other inputs). A log
    vouches only for checkpoints no newer than itself (or than ``latest``, for
    the write that link confirms). The result is ordered by checkpoint mtime,
    oldest first, which is completion order. With ``only_log``, no other log
    counts. A ``latest`` link that is still ``old_latest`` confirms nothing."""
    pat = _CONFIRM_RE.get(log_name)
    if pat is None:
        return []
    cands = glob.glob(os.path.join(glob.escape(rundir), log_name + "*"))
    cands = [c for c in cands
             if re.fullmatch(re.escape(log_name) + r"\d*", os.path.basename(c))
             and only_log in (None, os.path.basename(c))]
    if not cands:
        return []
    target = None
    latest_mtime = None
    try:
        target = os.path.basename(os.readlink(os.path.join(rundir, "latest")))
        latest_mtime = os.lstat(os.path.join(rundir, "latest")).st_mtime
    except OSError:
        pass
    if old_latest is not None and _latest(rundir) == old_latest:
        target = None
    def _log_mtime(path: str) -> float:
        try:
            return os.path.getmtime(path)
        except OSError:
            return 0.0
    announced: List[str] = []  # first-seen announced order, oldest log first
    vouched: Dict[str, float] = {}
    for log in sorted(cands, key=_log_mtime):
        log_mtime = _log_mtime(log)
        names: List[str] = []
        try:
            with open(log, errors="ignore") as fh:
                for line in fh:
                    m = pat.search(line)
                    if m:
                        names.append(m.group(1))
        except OSError:
            continue
        last_vouch = log_mtime
        # the drop-the-last-announced rule applies per attempt (per log)
        if names and log_name in _INFER_COMPLETION:
            if target not in ("pre_" + names[-1], "post_" + names[-1]):
                names = names[:-1]
            elif latest_mtime is not None:
                last_vouch = max(log_mtime, latest_mtime)
        for i, n in enumerate(names):
            if n == "dummy_step":
                continue
            if n not in announced:
                announced.append(n)
            v = last_vouch if i == len(names) - 1 else log_mtime
            vouched[n] = max(vouched.get(n, v), v)
    times = {n: _ck_mtime(rundir, n) for n in announced if _checkpoint_present(rundir, n)}
    # completion order: checkpoint mtime, announced order as the tiebreak
    # (synthetic same-second writes, coarse filesystems)
    return sorted((n for n in times if times[n] <= vouched[n]), key=lambda n: times[n])


def _ck_files(rundir: str, step: str) -> List[os.stat_result]:
    """The files of pre_<step>. A directory that is written again in place keeps its own time, so its files count."""
    top = os.path.join(rundir, "pre_" + step)
    files = [os.lstat(os.path.join(parent, name)) for parent, _, names in os.walk(top) for name in names]
    return [f for f in files if stat.S_ISREG(f.st_mode)] or [os.stat(top)]


def _ck_mtime(rundir: str, step: str) -> float:
    """The time of the newest file, or infinity while the files change."""
    try:
        return max(f.st_mtime for f in _ck_files(rundir, step))
    except OSError:
        return float("inf")


def _ck_state(rundir: str, step: str) -> Optional[List[int]]:
    """[time of the newest file in seconds, bytes, sum of the times of all files], which tells pre_<step> from another
    checkpoint of that name."""
    try:
        files = _ck_files(rundir, step)
    except OSError:
        return None
    times = [int(f.st_mtime) for f in files]
    return [max(times), sum(f.st_size for f in files), sum(times)]


def _latest(rundir: str) -> Optional[List[Any]]:
    """[target, time in seconds] of the ``latest`` link."""
    link = os.path.join(rundir, "latest")
    try:
        return [os.readlink(link), int(os.lstat(link).st_mtime)]
    except OSError:
        return None


def _tool_logs(rundir: str, log_name: str) -> List[str]:
    """The names of all tool logs, in the order in which the tool numbers them."""
    names = os.listdir(rundir) if os.path.isdir(rundir) else []
    return sorted((n for n in names if re.fullmatch(re.escape(log_name) + r"\d*", n)),
                  key=lambda n: int(n[len(log_name):] or 0))


def _log_head(path: str, size: Optional[int] = None) -> List[Any]:
    """[size, digest of the first 64 KiB] of a tool log, or of its first size bytes. A log begins with the time and the
    process of its tool, so no two runs write the same one. A log that cannot be read counts as empty."""
    head = b""
    try:
        with open(path, "rb") as fh:
            end = os.fstat(fh.fileno()).st_size
            size = end if size is None else min(size, end)
            head = fh.read(min(size, 1 << 16))
    except OSError:
        size = 0
    return [size, hashlib.sha256(head).hexdigest()]


def _announces(path: str, log_name: str, size: int = 0) -> bool:
    """Whether a tool log names a checkpoint in a line that ends after its first size bytes."""
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, size - 1000))
            return any(fh.tell() > size and _CONFIRM_RE[log_name].search(line.decode("latin-1")) for line in fh)
    except OSError:
        return False


def _new_checkpoints(rundir: str, log_name: str, marker: Dict[str, Any]) -> Dict[str, Any]:
    """The checkpoints that the marker's attempt wrote, {step: _ck_state}, oldest first.

    An attempt starts its tool once, so only the first new log is its own. When another log names checkpoints that it
    did not name when the attempt began, a second tool writes or wrote here, and nothing counts. Neither does what the
    attempt found here, checkpoints and the ``latest`` link, nor a checkpoint that was put here after the tool's last
    word: a copy keeps the times of its files, but not their change times. In a copy of the rundir all change times are
    new, so nothing counts there."""
    new, writing = [], []
    for name in _tool_logs(rundir, log_name):
        path = os.path.join(rundir, name)
        noted = marker["logs"].get(name)
        if noted is None or _log_head(path, noted[0]) != noted:
            new.append(name)
            noted = [0]
        if _announces(path, log_name, noted[0]):
            writing.append(name)
    if not writing or writing != new[:1] or os.stat(rundir).st_ino != marker["inode"]:
        return {}
    last_word = max(os.lstat(path).st_ctime for path in (os.path.join(rundir, name) for name in (new[0], "latest"))
                    if os.path.lexists(path))
    states = {step: _ck_state(rundir, step)
              for step in confirmed_checkpoints(rundir, log_name, new[0], marker["latest"])
              if max(f.st_ctime for f in _ck_files(rundir, step)) <= last_word}
    return {step: state for step, state in states.items() if state != marker["found"].get(step)}


def _own_checkpoints(rundir: str, log_name: str, marker: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The checkpoints that attempts with the marker's stage key wrote, {step: _ck_state}, oldest first. Without a
    marker, every confirmed one. A marker without this list does not tell when the user chose the start step, so none
    counts when its attempt kept an earlier one."""
    if marker is None or "own" not in marker:
        confirmed = confirmed_checkpoints(rundir, log_name)
        if marker is not None and not marker.get("resumed_from") \
                and any(_ck_mtime(rundir, step) < int(marker.get("ts", 0)) for step in confirmed):
            return {}
        return {step: _ck_state(rundir, step) for step in confirmed}
    own = dict(marker["own"])
    if "progress" not in marker:
        for step, state in _new_checkpoints(rundir, log_name, marker).items():
            own.pop(step, None)
            own[step] = state
    # A hook may save databases of its own in the same way, but no step starts from them.
    steps = marker.get("steps") or own
    return {step: state for step, state in own.items() if step in steps and _ck_state(rundir, step) == state}


def own_checkpoints(rundir: str, log_name: str = "genus.log") -> List[str]:
    """The steps whose checkpoint counts for a resume or an upload, oldest first."""
    return list(_own_checkpoints(rundir, log_name, _load_marker(rundir)[1]))


def up_to_ceiling(rundir: str, log_name: str, marker: Optional[Dict[str, Any]], own: List[str]) -> List[str]:
    """The own checkpoints that a resume may start from: none past the resume ceiling.

    The marker lists them in step order, the logs of a rundir without one name them in that order, and a run that
    starts at the ceiling writes only later ones."""
    ceiling = _RESUME_CEILING.get(log_name)
    orders = [announced_order(rundir, log_name)]
    if marker is not None and "own" in marker:
        orders = [own, *orders, [marker.get("start")]]
    for order in orders:
        if ceiling and ceiling in order:
            return [step for step in own if step in order[: order.index(ceiling) + 1]]
    return own


def announced_order(rundir: str, log_name: str = "genus.log") -> List[str]:
    """Step names in first-announced order across all log rotations.

    Once any attempt announced a step's boundary, its position here reflects
    true tool step order (a full run announces everything in order; partial
    runs re-announce prefixes). Used for the resume ceiling, where mtime
    order is wrong for mixed-generation rundirs: an old completed run's
    pre_write_regs has an EARLIER mtime than a fresh attempt's pre_clock_tree
    even though write_regs is a later step."""
    announced: List[str] = []
    for names in _log_announcements(rundir, log_name):
        for n in names:
            if n not in announced:
                announced.append(n)
    return announced


def _log_announcements(rundir: str, log_name: str) -> List[List[str]]:
    """Each log rotation's announced step names in log order, oldest log first."""
    pat = _CONFIRM_RE.get(log_name)
    if pat is None:
        return []
    cands = glob.glob(os.path.join(glob.escape(rundir), log_name + "*"))
    cands = [c for c in cands
             if re.fullmatch(re.escape(log_name) + r"\d*", os.path.basename(c))]

    def _log_mtime(path: str) -> float:
        try:
            return os.path.getmtime(path)
        except OSError:
            return 0.0
    logs: List[List[str]] = []
    for log in sorted(cands, key=_log_mtime):
        names: List[str] = []
        try:
            with open(log, errors="ignore") as fh:
                for line in fh:
                    m = pat.search(line)
                    if m:
                        names.append(m.group(1))
        except OSError:
            pass
        logs.append(names)
    return logs



def _marker_path(rundir: str) -> str:
    return os.path.join(rundir, MARKER_NAME)


def read_marker(rundir: str) -> Optional[Dict[str, Any]]:
    try:
        with open(_marker_path(rundir)) as fh:
            return json.load(fh)
    except Exception:
        return None


def _load_marker(rundir: str) -> Tuple[str, Optional[Dict[str, Any]]]:
    """The marker and its state: "ok", "absent", "unreadable" (an I/O error)
    or "corrupt" (read, but not a JSON object)."""
    try:
        with open(_marker_path(rundir)) as fh:
            text = fh.read()
    except FileNotFoundError:
        return "absent", None
    except OSError:
        return "unreadable", None
    try:
        data = json.loads(text)
    except ValueError:
        return "corrupt", None
    if not isinstance(data, dict):
        return "corrupt", None
    return "ok", data


def write_marker(rundir: str, data: Dict[str, Any]) -> None:
    """Replace the marker atomically, so a reader never sees a partial one."""
    tmp = None
    try:
        os.makedirs(rundir, exist_ok=True)
        tmp = f"{_marker_path(rundir)}.{os.getpid()}.tmp"
        with open(tmp, "w") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, _marker_path(rundir))
        tmp = None
    except Exception:
        # advisory state only; never fail the run over it
        pass
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _remove_checkpoint(path: str) -> None:
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            os.unlink(path)
    except OSError:
        pass


def clean_checkpoints(rundir: str) -> None:
    """Remove the marker, so that no checkpoint counts any more. They all stay on disk."""
    try:
        os.unlink(_marker_path(rundir))
    except OSError:
        pass


def record_end(rundir: str, log_name: str, cut_off: bool = False) -> None:
    """Note in the marker how the attempt ended and what it wrote, so that nothing written later counts as its own. An
    attempt without this note was killed."""
    try:
        marker = _load_marker(rundir)[1]
        if marker is None or "own" not in marker:
            return
        # an NFS client reads a directory anew after its own change
        write_marker(rundir, marker)
        own = _own_checkpoints(rundir, log_name, marker)
        progress = any(state != marker["own"].get(step) for step, state in own.items())
        burned = [step for step in marker["burned"] if step not in own]
        write_marker(rundir, dict(marker, own=own, burned=burned, progress=progress, cut_off=cut_off))
    except Exception:
        pass


def _spent_step(marker: Dict[str, Any]) -> Optional[str]:
    """The step that the last attempt went on from, or None when it may be tried again: the first attempt from a step
    that was killed or interrupted tells nothing about it. The second does, as a tool that stops at its prompt after an
    error is interrupted too."""
    if marker.get("cut_off", True) and not marker.get("second_try"):
        return None
    return marker.get("resumed_from")


def note_fetched(rundir: str, rec: Dict[str, Any]) -> None:
    """Note in the marker that pre_<step> now comes from the database, and with which stage key it was made."""
    marker = _load_marker(rundir)[1] or {}
    step, state = rec["step"], _ck_state(rundir, rec["step"])
    marker["fetched"] = {**marker.get("fetched", {}), step: [rec.get("stage_key"), state]}
    marker["found"] = {**marker.get("found", {}), step: state}
    write_marker(rundir, marker)


def keep_here(rundir: str) -> None:
    """Upload no checkpoint of the attempt that the marker describes: its run reads files that the stage key does not
    name, so nobody could tell whether they are the same elsewhere, or here after an edit."""
    marker = _load_marker(rundir)[1]
    if marker is not None and not marker.get("stays_here"):
        write_marker(rundir, dict(marker, stays_here=True))


def _start_databases(rundir: str, start_step: Optional[str], start_inclusive: bool, log_name: str,
                     steps: Sequence[str]) -> Set[str]:
    """The steps whose checkpoint a run may read that starts at start_step, or at the step after it."""
    if start_step is None:
        return set()
    if start_inclusive:
        return {start_step}
    order = [steps] if steps else _log_announcements(rundir, log_name)
    return {names[names.index(start_step) + 1] for names in order if start_step in names[:-1]}


def _steps_with_hooks(step_names: Sequence[str], hooks: Sequence[Any]) -> List[str]:
    """The steps from which a run with these hooks can start, in their order. Persistent steps are not among them."""
    names = list(step_names)
    for hook in hooks:
        if hook.step is None or hook.target_name not in names:
            continue
        place = names.index(hook.target_name)
        if hook.location == HookLocation.ReplaceStep:
            names[place] = hook.step.name
        elif hook.location in (HookLocation.InsertPreStep, HookLocation.InsertPostStep):
            names.insert(place + (hook.location == HookLocation.InsertPostStep), hook.step.name)
    return names


def _stage_key(driver: Any, stage_tag: str) -> Optional[str]:
    try:
        from hammer.vlsi.pd_cache import _build_cache_key
        return _build_cache_key(driver, stage_tag)
    except Exception:
        return None


def _db_enabled(driver: Optional[Any] = None) -> bool:
    if legacy_hammer.is_legacy_hammer(driver):
        return False
    env = os.environ.get(DB_ENABLE_ENV_VAR)
    if env is not None:
        return env.strip().lower() not in ("", "0", "false", "no", "off")
    if driver is not None:
        from hammer.vlsi import sledge_settings
        return sledge_settings.flag(driver, DB_ENABLE_SETTING_KEY, True)
    return True


def _provenance(driver: Any, rundir: str) -> dict:
    project = os.environ.get("HAMMER_PD_PROJECT")
    if not project:
        try:
            from hammer.vlsi import sledge_settings
            project = sledge_settings.text(driver, "vlsi.pd_cache.project")
        except Exception:
            project = None
    obj_dir = os.path.dirname(os.path.abspath(rundir))
    return {
        "triggering_user": os.environ.get("HAMMER_AIRFLOW_TRIGGERING_USER"),
        "dag_id": os.environ.get("HAMMER_AIRFLOW_DAG_ID"),
        "dag_run_id": os.environ.get("HAMMER_AIRFLOW_RUN_ID"),
        "workspace": os.environ.get("HAMMER_AIRFLOW_WORKSPACE") or os.path.dirname(obj_dir),
        "design": os.environ.get("HAMMER_AIRFLOW_DESIGN") or os.path.basename(obj_dir),
        "project": project,
    }


def _log_info(driver: Any, msg: str) -> None:
    try:
        driver.log.info(msg)
    except Exception:
        pass


def _log_warning(driver: Any, msg: str) -> None:
    try:
        driver.log.warning(msg)
    except Exception:
        pass


def _seconds_saved(rundir: str, first_step: str, resume_step: str) -> Optional[float]:
    """The time between the writes of two checkpoints, or None when one of them cannot be read."""
    first, last = _ck_state(rundir, first_step), _ck_state(rundir, resume_step)
    return float(max(0, last[0] - first[0])) if first and last else None


def _cpu_saved(rundir: str, first_step: str, resume_step: str):
    """CPU seconds the skipped steps burned, from the checkpoint CPU stamps.

    pd_cache's streamer writes pre_<step>.cpustamp beside each checkpoint as
    the tool confirms it, holding cumulative tool CPU at that moment. The
    difference between the first and the resume point is what a resume avoids
    re-running. Returns None when the stamps are absent (a run from before
    stamping, or a stage with no streamer), which the ledger records as
    unknown rather than zero.
    """
    def read(step):
        try:
            return float(open(os.path.join(rundir, f"pre_{step}.cpustamp")).read().strip())
        except (OSError, ValueError):
            return None
    a, b = read(first_step), read(resume_step)
    if a is None or b is None:
        return None
    return max(0.0, b - a)


def push_checkpoint_db(driver: Any, stage_tag: str, rundir: str,
                       log_name: str = "genus.log",
                       module: Optional[str] = None,
                       skip: Optional[str] = None) -> Optional[str]:
    """After a failed or paused run, upload the newest trusted checkpoint so
    another machine or a fresh checkout can resume this stage. Never raises.
    Returns the step it is done with: pushed, equal to skip (not uploaded
    again), or refused for good (the stage key moved, or the store failed for
    a reason other than I/O or the database connection, such as an oversized
    checkpoint or a missing privilege). Returns None when it tried nothing or
    hit an I/O or connection failure, so a later call may succeed."""
    try:
        if not is_enabled(driver) or not _db_enabled(driver):
            return None
        key = _stage_key(driver, stage_tag)
        if key is None:
            return None
        state, marker = _load_marker(rundir)
        if state == "unreadable":
            return None
        # a checkpoint past the resume ceiling can never seed a resume
        confirmed = up_to_ceiling(rundir, log_name, marker, list(_own_checkpoints(rundir, log_name, marker)))
        if not confirmed:
            return None
        step = confirmed[-1]
        if step == skip or marker is None or marker.get("stage_key") != key:
            return step
        if marker.get("stays_here"):
            _log_info(driver, f"Checkpoint pre_{step} stays on this machine: its run read files that only the scripts "
                              "name, and nothing would tell whether they are the same elsewhere.")
            return step
        path = os.path.join(rundir, "pre_" + step)
        # same floor measurement the local resume uses (checkpoint mtime span),
        # carried with the row so a cross-machine resume credits the skipped
        # steps' measured time in the ledger too
        saved = _seconds_saved(rundir, confirmed[0], step)
        from hammer.vlsi import pd_store
        from pathlib import Path
        try:
            size = pd_store.store_checkpoint(key, stage_tag, step, Path(path),
                                             saved_seconds=saved,
                                             saved_cpu_seconds=_cpu_saved(
                                                 rundir, confirmed[0], step),
                                             module=module,
                                             **_provenance(driver, rundir))
        except Exception as exc:
            # say why the push was skipped (an oversized checkpoint is the
            # common case) instead of vanishing into the outer catch-all
            _log_info(driver, f"Checkpoint push skipped: {exc}")
            db = pd_store.psycopg2
            retry = (OSError,) if db is None else (OSError, db.OperationalError, db.InterfaceError)
            return None if isinstance(exc, retry) else step
        _log_info(driver, f"Pushed checkpoint pre_{step} ({size / 1e6:.1f} MB "
                          "compressed) to the database for cross-machine resume.")
        return step
    except Exception:
        if os.environ.get("HAMMER_CHECKPOINT_DEBUG"):
            import traceback
            traceback.print_exc()
        return None


def clear_checkpoint_db(driver: Any, stage_tag: str,
                        rundir: Optional[str] = None) -> int:
    """Drop this stage's database checkpoints once it commits successfully, or when --force starts it anew.

    Clears the stage key in this rundir's marker (the current one when there
    is no marker), plus every key in the rundir's attempt lineage (the
    marker's key_history): the usual fix-the-config-then-succeed
    flow sweeps the rows its own broken predecessors pushed, while a teammate
    debugging a different config of the same design keeps their row (their
    keys are not in this rundir's lineage). Never raises; returns rows
    deleted."""
    try:
        if not _db_enabled(driver):
            return 0
        marker = read_marker(rundir) if rundir else None
        # After a block of a hierarchical design, the driver's settings are its parent's again.
        keys = [marker.get("stage_key"), *marker.get("key_history", [])] if marker else [_stage_key(driver, stage_tag)]
        keys = list(dict.fromkeys(k for k in keys if k))
        from hammer.vlsi import pd_store
        n = 0
        for k in keys:
            n += pd_store.delete_checkpoints(stage_key=k)
        if n:
            _log_info(driver, f"Cleared {n} database checkpoint(s) of this stage.")
        return n
    except Exception:
        if os.environ.get("HAMMER_CHECKPOINT_DEBUG"):
            import traceback
            traceback.print_exc()
        return 0


def _producer_moves(rec: Dict[str, Any], rundir: str) -> Optional[Dict[str, str]]:
    """The obj_dir (the row's workspace/design) and working directory a checkpoint was pushed from, each mapped to
    this run's, or None when the row does not name them."""
    workspace, design = rec.get("workspace"), rec.get("design")
    if not (isinstance(workspace, str) and os.path.isabs(workspace) and ".." not in workspace.split("/")
            and isinstance(design, str) and design not in ("", ".", "..") and "/" not in design):
        return None
    from hammer.vlsi import pd_cache
    stored_obj = os.path.normpath(os.path.join(workspace, design))
    obj_dir = os.path.dirname(os.path.abspath(rundir))
    moves = {stored_obj: obj_dir}
    stored_work, cwd = pd_cache._work_dir_beside(stored_obj, obj_dir), pd_cache._current_dir()
    if stored_work is not None and cwd is not None:
        moves[stored_work] = cwd
    return moves


def _materialize_db_checkpoint(rec: Dict[str, Any], rundir: str) -> Optional[str]:
    """Write a fetched checkpoint into rundir with its absolute links into the producer's obj_dir and working
    directory pointed at this run's, and return None, or why it cannot be used after removing it again."""
    from hammer.vlsi import pd_cache, pd_store
    moves = _producer_moves(rec, rundir) if rec.get("is_dir") else {}
    if moves is None:
        return "its row does not name the build directory it was pushed from"
    dest = pd_store.materialize_checkpoint(rec, Path(rundir))
    if not moves:
        note_fetched(rundir, rec)
        return None
    if os.path.islink(dest) or not os.path.isdir(dest):
        _remove_checkpoint(str(dest))
        return "it is not a plain directory"
    _, problems = pd_cache._relink_restored_links(Path(dest), moves)
    if problems:
        _remove_checkpoint(str(dest))
        return f"could not point {'; '.join(problems[:5])} at {os.path.dirname(os.path.abspath(rundir))}"
    note_fetched(rundir, rec)
    return None


def _log_start_over(driver: Any, step: str) -> None:
    _log_info(driver, f"Substep resume: the last run went on from step '{step}' and saved no later checkpoint to go on "
                      "from, so this run starts from the first step.")


def _db_fallback_plan(driver: Any, stage_tag: str, rundir: str) -> Optional[Dict[str, Any]]:
    """No usable local checkpoint: try the database. Downloads the newest
    checkpoint stored for this exact stage key and materializes it into the
    rundir. The row's existence is its trust: it was log-confirmed and
    key-matched when pushed. Never raises."""
    try:
        if not _db_enabled(driver):
            return None
        key = _stage_key(driver, stage_tag)
        if key is None:
            return None
        marker = read_marker(rundir)
        last = _spent_step(marker) if marker is not None and marker.get("stage_key") == key else None
        if last is not None:
            _log_start_over(driver, last)
            return None
        from hammer.vlsi import pd_store
        rec = pd_store.fetch_checkpoint(key)
        if rec is None:
            return None
        step = rec["step"]
        problem = _materialize_db_checkpoint(rec, rundir)
        if problem is not None:
            _log_warning(driver, f"Checkpoint pre_{step} in the database cannot be used here: {problem}. "
                                 "Starting from scratch instead.")
            return None
        _log_info(driver, f"Fetched checkpoint pre_{step} "
                          f"({rec['size_bytes'] / 1e6:.1f} MB) from the database.")
        return {"step": step, "saved_seconds": rec.get("saved_seconds"),
                "saved_cpu_seconds": rec.get("saved_cpu_seconds"),
                "key": key, "source": "database"}
    except Exception:
        return None


def _writes_checkpoints(tool: Any) -> bool:
    """Whether the tool's plugin writes a pre_<step> database between its steps."""
    for cls in type(tool).__mro__:
        code = getattr(vars(cls).get("do_between_steps"), "__code__", None)
        if code is None:
            continue
        if any("pre_" in const for const in code.co_consts if isinstance(const, str)):
            return True
        if "super" not in code.co_names:
            return False
    return False


def _database_set_up() -> bool:
    """Whether any setting names a cache database."""
    from hammer.vlsi import pd_store
    try:
        return any(source != "default" for _, source in pd_store.pg_fields().values())
    except Exception:
        return True


def ensure_step_checkpoint(driver: Any, stage_tag: str, rundir: str, step_name: str,
                           log_name: str = "genus.log"):
    """Validate a user-chosen start step: when the tool's plugin writes
    pre_<step> checkpoints, that of this step must exist locally or be
    fetchable from the database. Returns (ok, detail); on failure the detail
    says what is missing and what to type instead."""
    if _checkpoint_present(rundir, step_name):
        return True, "local"
    from hammer.vlsi import pd_store
    from hammer.vlsi.pd_cache import _STAGE_TOOL_ATTRS
    tool = getattr(driver, _STAGE_TOOL_ATTRS[stage_tag], None)
    if tool is not None and not _writes_checkpoints(tool):
        return True, "none needed"
    names = [os.path.basename(p)[len("pre_"):] for p in glob.glob(os.path.join(glob.escape(rundir), "pre_*"))]
    known = (read_marker(rundir) or {}).get("steps") or names
    steps = {n for n in names if n in known and re.fullmatch(r"[A-Za-z0-9_]+", n) and _checkpoint_present(rundir, n)}
    missing = f"there is no database pre_{step_name} in {rundir}"
    key = _stage_key(driver, stage_tag) if _db_enabled(driver) else None
    if key is not None:
        try:
            rec = pd_store.fetch_checkpoint(key, step=step_name)
            if rec is not None:
                problem = _materialize_db_checkpoint(rec, rundir)
                if problem is None:
                    return True, "database"
                return False, f"the database checkpoint for step '{step_name}' cannot be used here: {problem}."
            steps.update(r["step"] for r in pd_store.find_checkpoints(stage_key=key))
            missing += " or in the cache database"
        except Exception as exc:
            if _database_set_up():
                reason = str(exc).strip().partition("\n")[0].rstrip(".")
                missing += f", and the cache database cannot be used: {reason}"
    instead = f"Type one of these steps instead: {', '.join(sorted(steps))}. Or leave" if steps else "Leave"
    return False, f"{missing}. {instead} the step option out to run the whole stage."


def plan_resume(driver: Any, stage_tag: str, rundir: str, output_filename: str,
                log_name: str = "genus.log") -> Optional[Dict[str, Any]]:
    """Decide whether the coming run can resume from a checkpoint.

    Returns ``{"step": <name>, "saved_seconds": <float|None>, "key": <key>}``
    when a trusted checkpoint exists for unchanged inputs, else None (run from
    scratch). Never raises; any doubt means None.
    """
    try:
        if not is_enabled(driver):
            return None
        state, marker = _load_marker(rundir)
        confirmed = list(_own_checkpoints(rundir, log_name, marker))
        if not confirmed:
            return _db_fallback_plan(driver, stage_tag, rundir)
        # a key or marker we cannot read proves nothing either way
        key = _stage_key(driver, stage_tag)
        if key is None:
            return None
        if state == "unreadable":
            return None
        if marker is None or marker.get("stage_key") != key:
            # checkpoints came from different inputs (or we can't prove
            # otherwise). The database may still hold one pushed for the
            # CURRENT inputs (e.g. by another machine), so check it before
            # going scratch.
            return _db_fallback_plan(driver, stage_tag, rundir)
        # A present output json only means "completed" if it is newer than the
        # newest confirmed checkpoint. An older one is a leftover from an
        # earlier successful run that a later (killed) attempt superseded --
        # common when re-running a stage in a long-lived build dir.
        out_path = os.path.join(rundir, output_filename)
        if os.path.exists(out_path):
            try:
                newest_ck = max(_ck_mtime(rundir, c) for c in confirmed)
                if os.path.getmtime(out_path) > newest_ck:
                    return None  # genuinely completed; dep-check/cache own this
            except OSError:
                return None
        candidates = up_to_ceiling(rundir, log_name, marker, confirmed)
        last = _spent_step(marker)
        if last is not None and (not candidates or candidates[-1] == last or not marker.get("progress", True)):
            _log_start_over(driver, last)
            # drop the copies that the failed runs pushed to the database, so that none of them is fetched
            if _db_enabled(driver):
                try:
                    from hammer.vlsi import pd_store
                    for s in dict.fromkeys([*confirmed, last]):
                        pd_store.delete_checkpoints(stage_key=key, step=s)
                except Exception:
                    pass
            return None
        if not candidates:
            return _db_fallback_plan(driver, stage_tag, rundir)
        step = candidates[-1]
        # measured time of the completed steps, from checkpoint mtimes: the
        # span from the first confirmed boundary to the resume point. This is
        # a floor (the first step's own time isn't bracketed by checkpoints).
        saved = _seconds_saved(rundir, confirmed[0], step)
        return {"step": step, "saved_seconds": saved,
                "saved_cpu_seconds": _cpu_saved(rundir, confirmed[0], step),
                "key": key}
    except Exception:
        return None


def record_attempt(driver: Any, stage_tag: str, rundir: str,
                   resumed_from: Optional[str], start_step: Optional[str] = None,
                   start_inclusive: bool = True, log_name: str = "genus.log",
                   step_names: Sequence[str] = (), hooks: Sequence[Any] = ()) -> None:
    """Stamp the marker for the attempt that is about to run.

    ``own`` lists the checkpoints up to the start step that attempts with this
    stage key wrote here: the later ones belong to a run that this one replaces.
    ``burned`` lists all others, for a version of SledgeHammer that starts from
    any checkpoint which is not in that list.
    ``logs``, ``found`` and ``latest`` describe what the rundir holds now, so
    that what the attempt writes can be told from it, and ``inode`` tells the
    rundir from a copy. The stage key is null when it cannot be computed, or
    when the user chose a start step whose checkpoint is of other inputs: what
    such an attempt writes never counts.
    ``steps`` names the steps of the tool and of its hooks. ``stays_here`` is true
    while the checkpoints are made of files that the stage key does not name.
    """
    try:
        steps = _steps_with_hooks(step_names, hooks)
        key = _stage_key(driver, stage_tag)
        old = _load_marker(rundir)[1] or {}
        # it must not outlive a failed write, and an NFS client reads a directory anew after its own change
        clean_checkpoints(rundir)
        own = _own_checkpoints(rundir, log_name, old) if old.get("stage_key") == key else {}
        fetched = {step: noted for step, noted in old.get("fetched", {}).items()
                   if noted == [key, _ck_state(rundir, step)]}
        # lineage of config keys this rundir has attempted: lets a later
        # success clear the database rows its own earlier (differently
        # configured) attempts pushed, without touching anyone else's
        history = [*old.get("key_history", []), old.get("stage_key")]
        if resumed_from is None:
            starts = _start_databases(rundir, start_step, start_inclusive, log_name, steps)
            if any(s not in own and s not in fetched and _checkpoint_present(rundir, s) for s in starts):
                history.append(key)
                key, own = None, {}
            while own and list(own)[-1] not in starts:
                own.popitem()
        history = [k for k in dict.fromkeys(history) if k not in (None, key)][-10:]
        write_marker(rundir, {"stage_key": None, "key_history": history})
        found = [name[len("pre_"):] for name in os.listdir(rundir) if re.fullmatch(r"pre_[A-Za-z0-9_]+", name)]
        write_marker(rundir, {
            "stage_key": key,
            "ts": time.time(),
            "resumed_from": resumed_from,
            "start": resumed_from or start_step,
            "steps": steps,
            "stays_here": bool(own) and old.get("stays_here", False),
            "second_try": bool(old and resumed_from and old.get("stage_key") == key
                               and old.get("resumed_from") == resumed_from),
            "key_history": history,
            "own": own,
            "burned": [step for step in found if step not in own],
            "fetched": fetched,
            "logs": {name: _log_head(os.path.join(rundir, name)) for name in _tool_logs(rundir, log_name)},
            "found": {step: _ck_state(rundir, step) for step in found},
            "latest": _latest(rundir),
            "inode": os.stat(rundir).st_ino,
        })
    except Exception:
        pass
