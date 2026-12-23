"""The mode command: run this directory's build as plain Hammer or as SledgeHammer.

  mode set hammer          plain Hammer: run it with make syn, make par, ...
  mode set sledgehammer    SledgeHammer: run it with sledgehammer syn, sledgehammer par, ...
  mode                     which one it is now

Type it in the directory you build in. Finished stages are kept, and the next
one runs in the new mode.

It changes one line, vlsi.core.build_system, in the config that decides it:
the last one your build reads that sets it. If the builds here take it from
different configs, name one of them after the mode: mode set hammer build/top.
SLEDGE_DRYRUN=1 shows the change without making it.
"""
import argparse
import ast
import contextlib
import getpass
import glob
import json
import os
import re
import shutil
import sys
from typing import Any, Callable, Dict, Iterator, List, NamedTuple, NoReturn, Optional, Set, Tuple

import yaml

from hammer.config import dependency_record
from hammer.shell import project_mode, sledgehammer_cli
from hammer.shell.project_mode import KEY

MODES = ("hammer", "sledgehammer")
STAGES = ("syn", "par", "drc", "lvs")
VARIABLE = re.compile(r"\$(\w+|\{[^}]*\})")
SEARCH_DEPTH = 5
SEARCH_LIMIT = 5000
CONFIG_LIMIT = 1_000_000
# The files with settings that Hammer brings along or writes itself, which are no config of a project.
HAMMERS_OWN = re.compile(r"defaults(_types)?\.yml|(full|module)_config\.json|.*-(input|output|output-full)\.json")
ATTEMPT = ".substep_resume.json"  # SledgeHammer writes it in the rundir when a syn or par starts.
# At the end of a hammer.d, this makes it out of date for every Makefile, also one that names nothing it depends on.
REMAKE = ("\n# The files named above are not where they were, so make has to make this one again.\n"
          "$(lastword $(MAKEFILE_LIST)): .hammer.d-is-outdated\n.hammer.d-is-outdated:\n")


class Build(NamedTuple):
    obj_dir: str
    configs: Tuple[str, ...]  # The ones that decide its mode: the project's, then any that decide it for one stage.
    moved_from: str  # The folder it was made in, when it was copied or moved from there.
    outdated: bool  # Whether its hammer.d is for that other folder, or names a config that is gone.


class Unreadable(Exception):
    """A config that Hammer could not read either."""


def _exit(message: str) -> NoReturn:
    sys.exit(f"[sledgehammer] {message}")


def _shown(path: str) -> str:
    here = os.path.relpath(path, os.path.realpath(os.getcwd()))
    return os.path.abspath(path) if here.startswith(".") else here


def _once(paths: List[str]) -> List[str]:
    """The files or folders, without a second path to the same one."""
    seen: Dict[str, str] = {}
    for path in paths:
        seen.setdefault(os.path.realpath(path), path)
    return list(seen.values())


def _text(path: str) -> str:
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as f:
        return f.read()


def _filled(text: str) -> str:
    """The text with a word of the same length for each $VARIABLE."""
    return VARIABLE.sub(lambda m: "x" * len(m.group()), text)


def _settings(path: str, text: str) -> Dict[str, Any]:
    """What Hammer reads from a config with this text. A variable that only the Makefile sets reads as a word."""
    from hammer.config import load_config_from_string
    try:
        return load_config_from_string(text, path.endswith(".yml"))
    except Exception:
        try:
            return load_config_from_string(_filled(text), path.endswith(".yml"))
        except Exception as e:
            raise Unreadable(f"cannot read {_shown(path)}: {e}") from e


def _mode_in(path: str) -> Optional[str]:
    """The mode this config sets, or None when it does not set one."""
    try:
        text = _text(path)
    except OSError:
        return None
    settings = _settings(path, text) if "build_system" in text else {}
    return project_mode.known_name(settings[KEY] or "none") if KEY in settings else None


def _decider(configs: List[str]) -> Optional[str]:
    """The last of these configs that sets the mode, or None; empty when that may have been one that is gone."""
    for path in reversed(configs):
        if not os.path.isfile(path):
            return ""
        if _mode_in(path):
            return os.path.realpath(path)
    return None


def _values(path: str, text: str) -> List[Tuple[int, int]]:
    """The start and end of each value that the text gives the mode."""
    text = _filled(text)
    if not path.endswith(".yml"):
        text = text.replace("\t", " ")  # YAML has no tab indentation, which JSON allows.
    found: List[Tuple[int, int]] = []

    def walk(node: Optional[yaml.Node], prefix: str) -> None:
        for key, value in node.value if isinstance(node, yaml.MappingNode) else []:
            name = prefix + str(key.value)
            if name == KEY:
                start, end = value.start_mark.index, value.end_mark.index
                if start < key.end_mark.index:  # An alias: its node is where the anchor is, further up.
                    alias = re.compile(r"\s*:\s*(\*[^\s,\]}]+)").match(text, key.end_mark.index)
                    start, end = alias.span(1) if alias else (end, end)
                anchor = re.compile(r"(?:[&!]\S*\s+)*").match(text, start, end)
                start = anchor.end() if anchor else start
                found.append((start, start + len(text[start:end].rstrip())))
            elif KEY.startswith(name + "."):
                walk(value, name + ".")
    try:
        walk(yaml.compose(text, Loader=yaml.SafeLoader), "")
    except yaml.YAMLError as e:
        raise Unreadable(f"cannot read {_shown(path)}: {e}") from e
    return found


def _edited(path: str, mode: str) -> bytes:
    """The config with this mode and nothing else changed, which Hammer's own reader confirms; else an exit."""
    text = new = _text(path)
    for start, end in reversed(_values(path, text)):
        old = text[start:end]
        if not path.endswith(".yml"):
            value = json.dumps(mode)
        elif old[:1] in ("'", '"'):
            value = old[0] + mode + old[0]
        else:
            value = mode if old else " " + mode
        new = new[:start] + value + new[end:]
    try:
        settings = _settings(path, new)
    except Unreadable:
        settings = {}
    if KEY + "_meta" in settings or settings != {**_settings(path, text), KEY: mode}:
        _exit(f"{_shown(path)} sets {KEY} in a way that this command cannot change. Change it there by hand to {mode}.")
    return new.encode("utf-8", errors="surrogateescape")


def _write(path: str, data: bytes, keep_time: bool) -> None:
    """Change what a config holds, and with keep_time not its time, by which make decides what to redo."""
    st = os.stat(path)
    with open(path, "r+b") as f:
        f.write(data)
        f.truncate()
    if keep_time:
        with contextlib.suppress(PermissionError):  # Only its owner may set a time; _finished says what that costs.
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


def _read(obj_dir: str) -> Optional[Build]:
    """The build in obj_dir, or None when buildfile has not made one there."""
    try:
        lists, moved_from = project_mode.config_lists(obj_dir), project_mode.moved_from(obj_dir)
    except (OSError, UnicodeDecodeError):
        return None
    deciders = [_decider(configs) for configs in lists]
    configs = () if "" in deciders else tuple(dict.fromkeys(path for path in deciders if path))
    outdated = bool(moved_from) or not all(os.path.isfile(path) for paths in lists for path in paths)
    return Build(os.path.abspath(obj_dir), configs, moved_from, outdated) if lists else None


def _is(kind: Callable[[], bool]) -> bool:
    """What an entry's is_file or is_dir says; no for a link that this user may not follow."""
    try:
        return kind()
    except OSError:
        return False


def _below(top: str) -> Iterator[Tuple[str, List[str], bool]]:
    """(folder, its files, whether it is in a project below this one) from top down, through links, but not into
    rundirs, Hammer checkouts, plugins or .folders."""
    seen: Set[str] = set()
    level = [(top, False)]
    for _ in range(SEARCH_DEPTH + 1):
        folders, level = level, []
        for folder, other in folders:
            real = os.path.realpath(folder)
            if real in seen or len(seen) >= SEARCH_LIMIT:
                continue
            seen.add(real)
            try:
                entries = sorted(os.scandir(folder), key=lambda entry: entry.name)
            except OSError:
                continue
            files = [entry.name for entry in entries if _is(entry.is_file)]
            build = "hammer.d" in files
            other = other or (folder != top and "Makefile" in files and not build and os.path.isfile("Makefile"))
            yield folder, files, other
            for d in [entry.path for entry in entries if not build and _is(entry.is_dir)]:
                if not re.match(r"\.|hammer-.*-plugins?$|.*-rundir$", os.path.basename(d)) \
                        and not os.path.isfile(os.path.join(d, "hammer", "vlsi", "__init__.py")):
                    level.append((d, other))


def _here() -> List[Tuple[str, List[str]]]:
    """The folders of this project with their files; those of the projects below it too when it has no build and no
    config that sets the mode."""
    found = list(_below("."))
    own = [(folder, files) for folder, files, other in found if not other]
    if any("hammer.d" in files for _, files in own) or _setting_it(own):
        return own
    return [(folder, files) for folder, files, _ in found]


def _found(where: Optional[str]) -> List[str]:
    """The build folders meant: those in the named folder, or the one this directory is in, or $OBJ_DIR, or all here."""
    if where:
        return [folder for folder, files, _ in _below(where) if "hammer.d" in files]
    here = os.path.realpath(os.getcwd())
    around = [here]
    while os.path.dirname(around[-1]) != around[-1]:
        around.append(os.path.dirname(around[-1]))
    for folder in [*around, os.environ.get("OBJ_DIR") or here]:
        if os.path.isfile(os.path.join(folder, "hammer.d")):
            return [folder]
    return _once([folder for folder, files in _here() if "hammer.d" in files] + _registered(here))


def _registered(here: str) -> List[str]:
    """The build folders of this directory's DAGs; where make runs, only those of the DAGs that it made here."""
    dags, _ = sledgehammer_cli._dags_folder()
    user = getpass.getuser()
    found = []
    for design, obj_dir in sledgehammer_cli._dags_for_cwd(dags, user):
        made_in = sledgehammer_cli._dag_obj_dir(os.path.join(dags, f"sledgehammer_{design}_{user}.py"), "WORK_DIR")
        if not made_in or os.path.realpath(made_in) == here or not os.path.isfile("Makefile"):
            found.append(obj_dir)
    return found


def _builds(folders: List[str]) -> List[Build]:
    """The builds in these folders that have a config which decides their mode. One that was copied or moved here
    counts only when there is no other, as it may be somebody's backup."""
    builds, problems = [], []
    for obj_dir in folders:
        try:
            build = _read(obj_dir)
            if build and build.configs:
                builds.append(build)
        except Unreadable as e:
            problems.append(str(e))
    if problems and not builds:
        _exit(problems[0])
    for problem in problems:
        print(f"[sledgehammer] left out a build: {problem}")
    return [build for build in builds if not build.moved_from] or builds


def _setting_it(folders: List[Tuple[str, List[str]]]) -> List[str]:
    """The configs in these folders that set the mode, for a directory without a build."""
    found = []
    for folder, files in folders:
        for name in files if "hammer.d" not in files else []:
            path = os.path.realpath(os.path.join(folder, name))
            if name.endswith((".yml", ".json")) and not HAMMERS_OWN.fullmatch(name) \
                    and os.path.getsize(path) < CONFIG_LIMIT:
                with contextlib.suppress(Unreadable):
                    found += [path] if _mode_in(path) else []
    return list(dict.fromkeys(found))


def _rows(builds: List[Build]) -> List[str]:
    return [f"{_shown(b.obj_dir)} is in {_mode_in(b.configs[0])} mode, set in {_shown(b.configs[0])}" for b in builds]


def typed(mode: str, obj_dir: Optional[str] = None) -> str:
    """What to type to set the mode, naming obj_dir when the command would not find it from this directory."""
    found = shutil.which("mode")
    ours = found and os.path.exists(os.path.join(os.path.dirname(os.path.realpath(found)), "sledgehammer"))
    elsewhere = obj_dir and os.path.realpath(obj_dir) not in map(os.path.realpath, _found(None))
    folder = f" {_shown(obj_dir)}" if obj_dir and elsewhere else ""
    return ("" if ours else "sledgehammer ") + f"mode set {mode}{folder}"


def _show() -> int:
    builds = _builds(_found(None))
    configs = [path for b in builds for path in b.configs] or _setting_it(_here())
    if not configs:
        _exit(f"no config here sets {KEY}. Type this in the directory you build in.")
    for row in _rows(builds) or [f"{_shown(path)} says {_mode_in(path)}; no build here reads it yet"
                                 for path in configs]:
        print(f"[sledgehammer] {row}")
    print("[sledgehammer] change it with: "
          + ", or ".join(typed(mode) for mode in MODES if any(_mode_in(path) != mode for path in configs)))
    return 0


def _pick(mode: str, where: Optional[str], builds: List[Build]) -> Tuple[Tuple[str, ...], List[Build]]:
    """The configs to change and the builds they decide, or an exit that says what to do."""
    if len({b.configs for b in builds}) == 1:
        return builds[0].configs, builds
    if builds:
        _exit("the builds here take their mode from different configs:\n  " + "\n  ".join(_rows(builds))
              + f"\n  Name one: {typed(mode)} {_shown(builds[0].obj_dir)}")
    found = _setting_it(_here()) if not where else []
    if len(found) == 1:
        return tuple(found), []
    if found:
        _exit("more than one config sets the mode, and no build here reads one of them yet:\n"
              + "\n".join(f"  {_shown(path)}  {_mode_in(path)}" for path in found)
              + f"\n  Run buildfile first, which records the ones your build reads, then type this again."
              f"\n  If your build is somewhere else, name its folder: {typed(mode)} <folder>")
    _exit((f"no build in {where} has a config that sets {KEY}." if where else f"no config here sets {KEY}.")
          + f"\n  Type this in the directory you build in, or add this line to one of your configs: {KEY}: {mode}")


def _stop_if_running(build: Build) -> None:
    """Exit while an Airflow run works in the build: the stages it has still to start would be in another mode."""
    if not os.path.exists(os.path.join(build.obj_dir, sledgehammer_cli._RUN_LOCK_NAME)):
        return
    sledgehammer_cli._load_secrets()
    kind, text = sledgehammer_cli._run_lock(build.obj_dir) \
        or ("unknown", f"could not check whether an Airflow run works in {build.obj_dir}")
    if kind in ("live", "busy"):
        _exit(f"{text}\n  The mode is not changed.")
    if kind == "unknown":
        print(f"[sledgehammer] {text.splitlines()[0]}")


def _time(path: str) -> int:
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return 0


def _blocks_without_record(build: Build, done: Dict[str, List[str]]) -> List[str]:
    """The first finished stage of each block that the block's own record does not hold, such as par-Core."""
    found: Dict[str, str] = {}
    for stage in STAGES:
        for name in (os.path.basename(os.path.dirname(output)) for output in done[stage]):
            block = name[len(stage) + 1:]
            try:
                kept = json.loads(_text(dependency_record(build.obj_dir, block))).get(f"{stage}.needsToRerun") is False
            except (OSError, ValueError, AttributeError):
                kept = False
            if not kept:
                found.setdefault(block, name)
    return list(found.values())


def _finished(build: Build, mode: str) -> List[str]:
    """What the next run in this mode does with the build's finished stages."""
    hammer_d = _text(os.path.join(build.obj_dir, "hammer.d"))
    # Those in the folders that hammer.d names: syn-rundir, or in a hierarchical build syn-<module> for each module.
    done = {stage: [path for path in sorted(glob.glob(os.path.join(glob.escape(build.obj_dir), f"{stage}-*",
                                                                   f"{stage}-output-full.json")))
                    if path[len(build.obj_dir):] in hammer_d] for stage in STAGES}
    if not done["syn"]:
        return []
    modules = os.path.basename(os.path.dirname(done["syn"][0])) != "syn-rundir"
    if modules and mode == "sledgehammer":
        again = _blocks_without_record(build, done)
        if again:
            return [f"{', '.join(again)} and later stages run once more: SledgeHammer has no record of the last run"]
    try:
        records = dict.fromkeys((f"{s}.needsToRerun" for s in STAGES), False) if modules \
            else json.loads(_text(dependency_record(build.obj_dir)))
    except (OSError, ValueError):
        records = {}
    if mode == "sledgehammer":
        again = [s for s in STAGES if done[s] and records.get(f"{s}.needsToRerun") is not False]
        return [f"{again[0]} and later stages run once more: SledgeHammer has no record of the last {again[0]}"
                if again else "finished stages are kept"]
    listed = re.search(r"^HAMMER_DEPENDENCIES \?= (.*)$", hammer_d, re.M)
    oldest = min(map(_time, done["syn"]))
    newer = [path for path in (listed.group(1).split() if listed else []) if _time(path) > oldest]
    if newer:
        return [f"make runs syn and the stages after it again: {_shown(newer[0])} is newer than the last syn"]
    # A stage that finished once and failed later still has its old output, which is all that make looks at. The other
    # files in a par rundir can also be newer because someone opened the layout there.
    failed = []
    for stage in STAGES:
        for output in done[stage]:
            rundir = os.path.dirname(output)
            name = os.path.basename(rundir).replace("-rundir", "")
            known = stage == "syn" or _time(os.path.join(rundir, ATTEMPT)) > _time(output) if modules \
                else records.get(f"{stage}.needsToRerun") is True
            newest = max(_time(entry.path) for entry in os.scandir(rundir))
            if known and newest > _time(output) + 1e9:
                failed.append(name)
    return [f"the last {name} may have failed, which make does not see: if it did, type make redo-{name}"
            for name in failed] or ["finished stages are kept"]


def _has_dag(build: Build) -> bool:
    """Whether the last buildfile also made this user's DAG and registered it; in the other modes it makes none. One
    that another checkout's Hammer made does not count, nor one on another Python where stages get no cache, nor one
    that is named after the last folder of its path only, as other builds can have that name too."""
    from hammer.shell.dags_folder import dag_id_in, has_last_folder_only
    dag = os.path.join(build.obj_dir, "hammer_dag.py")
    folder, _ = sledgehammer_cli._dags_folder()
    user = getpass.getuser()
    python = sledgehammer_cli._other_python(dag)
    return _time(dag) >= _time(os.path.join(build.obj_dir, "hammer.d")) and os.path.isdir(folder) \
        and not (python and any(sledgehammer_cli._made_with(python))) \
        and not (has_last_folder_only(dag_id_in(dag), build.obj_dir, user) and not _names_its_dag(build)) \
        and any(os.path.realpath(entry.path) == os.path.realpath(dag) for entry in os.scandir(folder)
                # vlsi.core.airflow_dag_id gives a DAG a name without its user.
                if entry.name.endswith(f"_{user}.py") or not entry.name.startswith("sledgehammer_"))


def _names_its_dag(build: Build) -> bool:
    """Whether one of its configs gives the DAG its name, which can be any."""
    return any("airflow_dag_id" in _text(path) for configs in project_mode.config_lists(build.obj_dir)
               for path in configs if os.path.isfile(path))


def without_dag(makefiles: List[str], started: int) -> List[str]:
    """Each hammer.d among these files that make has to make again: its build is in sledgehammer mode and has no DAG, or
    it is outdated. Not one that is newer than started. make itself sees none of this in the file times."""
    found = []
    # A Makefile that hands its targets on to one in another folder includes no hammer.d itself.
    for path in _once([path for path in makefiles if os.path.basename(path) == "hammer.d"]
                      or [os.path.join(folder, "hammer.d") for folder in _found(None)]):
        obj_dir = os.path.dirname(path) or "."
        if _time(path) >= started or not os.access(obj_dir, os.W_OK):
            continue
        with contextlib.suppress(OSError, Unreadable):
            build = _read(obj_dir)
            on = build and build.configs and _mode_in(build.configs[0]) == "sledgehammer"
            if build and (build.outdated or (on and not _has_dag(build))):
                found.append(path)
    return found


@contextlib.contextmanager
def set_aside(paths: List[str]) -> Iterator[None]:
    """Give these files another name while make runs, so that it makes them again; one that it does not make returns."""
    kept = {path: f"{path}.{os.getpid()}.old" for path in paths}
    try:
        for path, old in kept.items():
            os.replace(path, old)
        yield
    finally:
        for path, old in kept.items():
            if os.path.exists(old) and os.path.exists(path):
                os.unlink(old)
            elif os.path.exists(old):
                os.replace(old, path)


def plain_config(dag_file: str, tools: Optional[str]) -> Optional[str]:
    """The config that puts the runs of this DAG in hammer mode, in which its stages refuse to run, or None."""
    names = ("ENV_CONFIGS", "PROJ_CONFIGS", "PROJ_CONFS_BY_TOOLS", "DEFAULT_TOOLS", "STAGE_CONFIGS")
    try:
        with open(dag_file, encoding="utf-8") as f:
            named = [(node.targets[0], node.value) for node in ast.parse(f.read()).body if isinstance(node, ast.Assign)]
        baked = {name.id: ast.literal_eval(value) for name, value in named
                 if isinstance(name, ast.Name) and name.id in names}
        project = baked.get("PROJ_CONFS_BY_TOOLS", {}).get(tools or baked.get("DEFAULT_TOOLS"), baked["PROJ_CONFIGS"])
        for_one_stage = {path for paths in baked.get("STAGE_CONFIGS", {}).values() for path in paths}
        configs = baked.get("ENV_CONFIGS", []) + [path for path in project if path not in for_one_stage]
        return _shown(_decider(configs) or configs[-1]) if project_mode.mode_of(configs) == "hammer" else None
    except Exception:
        return None  # Not known to be in hammer mode, so the run goes on and its stages decide.


def _outdated(folders: List[str], builds: List[Build]) -> List[Build]:
    """The builds in these folders that are outdated. A copy of a build in this directory may be somebody's backup: it
    is left out, unless these builds, which decide what changes, are all copied or moved ones."""
    here = os.path.join(os.path.realpath(os.getcwd()), "")
    moved = all(build.moved_from for build in builds)
    found = []
    for folder in folders:
        with contextlib.suppress(Unreadable):
            build = _read(folder)
            if build and build.outdated and (moved or not os.path.realpath(build.moved_from).startswith(here)):
                found.append(build)
    return found


def _set(mode: str, where: Optional[str]) -> int:
    folders = _found(where)
    builds = _builds(folders)
    outdated = _outdated(folders, builds)
    moved = any(build.moved_from for build in outdated) and all(build.moved_from for build in builds)
    for path in [os.path.join(b.obj_dir, "hammer.d") for b in outdated if not os.environ.get("SLEDGE_DRYRUN")]:
        with contextlib.suppress(OSError):
            if not _text(path).endswith(REMAKE):
                with open(path, "a", encoding="utf-8") as f:
                    f.write(REMAKE)
    configs, builds = _pick(mode, where, builds)
    was = next((now for now in map(_mode_in, configs) if now != mode), mode)
    edits = {path: _edited(path, mode) for path in configs if _mode_in(path) != mode}
    if os.environ.get("SLEDGE_DRYRUN"):
        for path in configs:
            print(f"[dryrun] {_shown(path)}: {_mode_in(path)} -> {mode}")
        return 0
    for build in builds if edits else []:
        if not build.moved_from:
            _stop_if_running(build)
    for path, data in edits.items():
        try:  # The results in a copied or moved build name files where it came from, so there make is to start again.
            _write(path, data, keep_time=not moved)
        except OSError as e:
            _exit(f"cannot change {_shown(path)}: {e.strerror or e}.")

    print("[sledgehammer] the mode is " + (f"now {mode}; it was {was}" if was != mode else f"already {mode}")
          + f" (set in {' and '.join(map(_shown, configs))})")
    for build in builds:
        again = ", so make starts again from syn" if edits and mode == "hammer" else ""
        for line in [f"copied or moved here from {build.moved_from}{again}"] if build.moved_from \
                else _finished(build, mode):
            print(f"[sledgehammer] {_shown(build.obj_dir)}: {line}")
    for path in edits:
        if os.path.isabs(_shown(path)):
            print(f"[sledgehammer] every build that reads {path} is in {mode} mode now")
    without = [_shown(build.obj_dir) for build in builds if not _has_dag(build)]
    if mode == "hammer":
        listed = "".join(_text(os.path.join(build.obj_dir, "hammer.d")) for build in builds)
        module = re.search(r"/syn(-[^/\s]+)/syn-output-full\.json", listed)  # Its make targets name each module.
        of = module.group(1).replace("-rundir", "") if module else ""
        steps = f"make syn{of}, make par{of}, ..."
    elif builds and not without:
        steps = "sledgehammer syn, sledgehammer par, ..."
    else:
        which = f" for {' and '.join(without)}" if len(builds) > 1 else ""
        steps = f"sledgehammer buildfile{which} (with the variables you give make, if any), then sledgehammer syn, ..."
    print(f"[sledgehammer] next: {steps}")
    return 0


def main(args: List[str]) -> int:
    p = argparse.ArgumentParser(prog="mode", usage="mode set <sledgehammer/hammer>", add_help=False,
                                description=str(__doc__).split("\n", 1)[-1],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    for word in ("set", "mode", "folder"):
        p.add_argument(word, nargs="?", help=argparse.SUPPRESS)
    if sledgehammer_cli.HELP_WORDS & set(args):
        p.print_help()
        return 0
    a = p.parse_args(args)
    if a.set is None:
        return _show()
    if a.set != "set" or a.mode is None:
        p.error("type mode set hammer, or mode set sledgehammer")
    if a.mode.lower() not in MODES:
        p.error(f"the mode is hammer or sledgehammer, not {a.mode}")
    if a.folder and not os.path.isdir(a.folder):
        p.error(f"{a.folder} is not a folder here; after the mode comes a build folder, or nothing")
    try:
        return _set(a.mode.lower(), a.folder)
    except Unreadable as e:
        _exit(str(e))
