"""
A note of each stage's last run, kept beside the stage's record: its run folder, the result files it left there, the
digest of its settings, and the content of the text files that its scripts name. While all of that holds, the stage is
skipped or a failed run goes on. The run folder holds the last two and whether the run has finished as well, so an old
copy of it is not taken for the last run.
"""
from __future__ import annotations

import contextlib
import glob
import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple, Union

from hammer.config import forget_settings_digest

from . import fingerprints

_SCRIPT_SUFFIXES = (".tcl", ".tk", ".sdc", ".cpf", ".upf", ".mmmc", ".py", ".sh", ".csh", ".f")
_NETLIST_SUFFIXES = (".sp", ".spi", ".spice", ".cdl", ".cir", ".ckt")
_FOLLOWED_SUFFIXES = _SCRIPT_SUFFIXES + _NETLIST_SUFFIXES + fingerprints.RTL_INCLUDE_SUFFIXES
_SCRIPT_LIMIT = 4 * 1024 * 1024
_OTHER_LIMIT = 64 * 1024 * 1024

# In the archive of a result that the cache keeps: what the scripts that made it read.
_STORED_LIST = ".pd_cache_files.json"

# Stands in a note for the working folder when that does not hold the build folder.
_WORK_DIR = "<WORK_DIR>"

# How the scripts use a file that they name, as flags; they may read or write a file that has none of them.
_WRITTEN, _READ, _PULLED_IN = 1, 2, 4

# What a tool says about its step that writes the netlist or layout.
_WRITE_STEPS = {"syn": "ran_write_outputs", "par": "ran_write_design"}

# Exit code 1 of these programs only says that nothing was found or that there is a difference.
_ANSWERS = re.compile(r"^(?:\w*grep|diff|cmp)$")

_NO_INPUT = re.compile(r"(?i)(?:\.(?:logv?\d*|vcd)|(?:^|[/_.-])logs?)$|^/(?:dev|proc|sys)/")
_SUFFIX = re.compile(r"\.[A-Za-z]\w*$")
_ONE_FILE = re.compile(r"^\S+\.[A-Za-z]\w*$")
_SPLIT = re.compile(fingerprints.PATH_SEPARATORS)
_QUOTED = re.compile(r'"([^"\n]+)"|\{([^{}\n]+)\}|<([^<>\n]+)>')
_COMMENT = re.compile(r"(?i)\s*(?://|#(?!\s*%?\s*include\b))")
_PULLS_IN = re.compile(r'(?i)(?:^|[\s;\[{`#%.])(source|read_sdc|include)(?=[\s"<{])')
_WRITES = re.compile(r"(?i)>|(?:^|[\s;\[{-])(?:write|report|result|save|redirect|out|copy|cp|rename|mv|open|exec|tee|"
                     r"dump|(?:def|lef|rc)out\b)")
_READS = re.compile(r"(?i)(?:^|[\s;\[{_-])(?:read|load|import|restore|parse|init|exists|sdc|map|liberty|"
                    r"(?:def|lef)in\b)")
_NESTED = re.compile(r'(?im)^[ \t]*(?:[`.]|#[ \t]*%?[ \t]*)?(?:source|read_sdc|inc(?:lude)?)(?=[ \t"<]).*$')
_RTL_COMMENT = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
_RTL_NAME = re.compile(r'(?:(`include|\$\w+)\s*\(?\s*)?["<]([^"<>\n]+)[">]')
_VARIABLE = re.compile(r"\$(?:(?:::)?env\((\w+)\)|\{(?:::)?(\w+(?:\(\w+\))?)\}|(?:::)?(\w+(?:\(\w+\))?)(?![\w(]))")
_MARKED = re.compile("\1(\\w+)\1")
_NOTED_VARIABLE = re.compile(r"\$\{(\w+)\}")
_NOTED_VALUE = re.compile(r"\$\w+")
_UNKNOWN = re.compile(r"\$\{\w+\}|\*")
_INFO_SCRIPT = re.compile(r"\[\s*info\s+script\s*\]")
_FILE_COMMAND = re.compile(r"\[\s*file\s+(dirname|normalize|join)\s+([^\[\]]*)\]")
_SET = re.compile(r"\s*set\s+(?:::)?(\w+(?:\(\w+\))?)\s+(.+?)[\s;]*$")


def _expand(name: str) -> str:
    return os.path.expanduser(_NOTED_VARIABLE.sub(lambda m: os.environ.get(m.group(1), m.group(0)), name))


def _plain(path: str) -> str:
    """path without its . and .. parts. A .. behind a link leads where the system goes, not where the text does."""
    plain = os.path.normpath(path)
    if ".." in path and os.path.realpath(path) != os.path.realpath(plain):
        return os.path.realpath(path)
    return plain


def _place(name: str, obj_dir: str, work_dir: str) -> str:
    """The path of a file as a note names it."""
    if name.startswith(_WORK_DIR + os.sep):
        name = work_dir + name[len(_WORK_DIR):]
    return _plain(os.path.join(obj_dir, _expand(name)))


def _is_text(path: str) -> bool:
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            return False
        with open(path, "rb") as f:
            return b"\0" not in f.read(4096)
    except (OSError, ValueError):
        return False


def _digest(path: str) -> str:
    """What tells the content of a text file from another one, empty when there is no such file."""
    if not _is_text(path):
        return ""
    try:
        st = os.stat(path)
        if st.st_size > fingerprints.CONTENT_HASH_LIMIT:
            return f"{st.st_size}:{st.st_mtime_ns}"
        return fingerprints.sha256_file(path)
    except OSError:
        return ""


def _has_content(path: str) -> bool:
    try:
        return bool(os.listdir(path)) if os.path.isdir(path) else os.path.getsize(path) > 0
    except (OSError, ValueError):
        return False


def _state(path: Union[str, int]) -> Optional[Tuple[int, int]]:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_ctime_ns, st.st_size


def _state_now(path: str) -> Optional[Tuple[int, int]]:
    """_state of a file that may lie on a file server, whose newest state is known only once the file is open."""
    try:
        with open(path, "rb") as f:
            return _state(f.fileno())
    except OSError:
        return _state(path)


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, (list, tuple, dict)):
        for v in value.values() if isinstance(value, dict) else value:
            yield from _strings(v)


def _words(line: str) -> List[str]:
    quoted = [a or b or c for a, b, c in _QUOTED.findall(line)]
    return [w for w in dict.fromkeys(w.strip() for w in quoted + _SPLIT.split(line)) if w]


def _file_command(m: re.Match[str]) -> str:
    """The value of Tcl's [file dirname x], [file normalize x] or [file join x y]."""
    parts = re.sub(r'["{}]', " ", m.group(2)).split()
    if not parts:
        return ""
    if m.group(1) == "join":
        return os.path.join(*parts)
    return os.path.dirname(parts[0]) if m.group(1) == "dirname" else parts[0]


class _FilesNamed:
    """
    The text files that a command line and its scripts name, and what those pull in, as {name: how it is used}, also
    those that are not there. ${X} in a name stands for an environment variable, so that another value of it counts
    as a change too.
    """

    def __init__(self, run_dir: str, cwd: str, fingerprinted: Set[str], rtl: Set[str], elaborated: bool) -> None:
        self.names: Dict[str, int] = {}
        self.written: Set[str] = set()
        self._run_dir = run_dir
        self._cwd = cwd
        self._fingerprinted = fingerprinted
        self._rtl = rtl
        self._elaborated = elaborated
        self._folders: List[str] = []
        self._variables: Dict[str, str] = {}
        self._seen: Set[Tuple[Any, ...]] = set()

    def add_command(self, args: Sequence[str]) -> None:
        for i, arg in enumerate(args):
            for word in [arg, *_words(arg)]:
                own = os.path.normpath(os.path.join(self._cwd, word)).startswith(self._run_dir + os.sep)
                if i or (own and os.sep in word):
                    self._add(word, self._cwd, _WRITTEN if _WRITES.search(arg) else 0, follow=True, script=own)

    def _add(self, word: str, folder: str, use: int, follow: bool = False, script: bool = False, rtl: bool = False,
             note: bool = True) -> None:
        if (word, folder, use, follow, script, rtl, note) in self._seen:
            return
        self._seen.add((word, folder, use, follow, script, rtl, note))
        name = _MARKED.sub(r"${\1}", word.replace("\0", " "))
        path = _expand(name)
        if _NO_INPUT.search(path) or not (os.path.isabs(path) or follow or _SUFFIX.search(path)):
            return
        folders = [""]
        if not os.path.isabs(path):
            folders = [self._cwd, folder] + (self._folders if follow or use == _READ else [])
        head, tail = os.path.split(path)
        if head and not _UNKNOWN.search(head) and _UNKNOWN.search(tail) and (follow or "*" in tail):
            # Only the program knows which of these scripts it takes, as in source /scripts/$name.tcl.
            for place in dict.fromkeys(os.path.join(d, head) for d in folders):
                for match in glob.glob(os.path.join(glob.escape(place), _UNKNOWN.sub("*", tail))):
                    if use == _READ or match.lower().endswith(_SCRIPT_SUFFIXES):
                        self._add(match, folder, use, follow, script, rtl, note)
        places = {place: _plain(_expand(place)) for place in (os.path.join(d, name) for d in folders)}
        missing = use != _WRITTEN and _ONE_FILE.search(word) and not any(map(os.path.exists, places.values()))
        for name, path in places.items():
            if use == _WRITTEN:
                self.written.add(os.path.realpath(path))
            text = _is_text(path)
            if os.path.isdir(path) and path not in self._folders:
                self._folders.append(path)
            if note and (text or missing) and path not in self._fingerprinted and path not in self._rtl:
                self.names[name] = use | self.names.get(name, 0)
            if text and (follow or path.lower().endswith(_FOLLOWED_SUFFIXES)):
                self._follow(path, script or path.lower().endswith(_SCRIPT_SUFFIXES), rtl or path in self._rtl)

    def _follow(self, path: str, script: bool, rtl: bool) -> None:
        """Add what a file names: in a script every path, in RTL its headers and data, in others what they include."""
        size = os.path.getsize(path)
        script = script and size <= _SCRIPT_LIMIT
        if (path, script, rtl) in self._seen or size > _OTHER_LIMIT:
            return
        self._seen.add((path, script, rtl))
        with open(path, "rb") as f:
            text = f.read().decode("utf-8", "replace")
        folder = os.path.dirname(path)
        if script:
            for line in text.replace("\\\n", " ").splitlines():
                if not _COMMENT.match(line):
                    self._add_script_line(line, path, folder)
        elif path.lower().endswith(fingerprints.RTL_INCLUDE_SUFFIXES):
            for before, word in dict.fromkeys(_RTL_NAME.findall(_RTL_COMMENT.sub(" ", text))):
                if before == "`include":
                    self._add(word, folder, _PULLED_IN, follow=True, rtl=rtl, note=not (rtl and self._elaborated))
                elif before.startswith("$readmem") or (not before and _SUFFIX.search(word)):
                    self._add(word, folder, _PULLED_IN, follow=True, rtl=rtl)
        else:
            for line in _NESTED.findall(text):
                for word in _words(self._with_values(line, path)):
                    self._add(word, folder, _PULLED_IN, follow=True, rtl=rtl)

    def _add_script_line(self, line: str, path: str, folder: str) -> None:
        line = self._with_values(line, path)
        assignment = _SET.match(line)
        if assignment:
            self._variables[assignment.group(1)] = assignment.group(2).strip('"{}').replace(" ", "\0")
        pulls_in = _PULLS_IN.search(line)
        use = _PULLED_IN if pulls_in else _WRITTEN if _WRITES.search(line) else _READ if _READS.search(line) else 0
        script = pulls_in is not None and pulls_in.group(1).lower() != "include"
        for word in _words(line):
            self._add(word, folder, use, follow=pulls_in is not None, script=script)

    def _with_values(self, line: str, path: str) -> str:
        """line with its variables and file commands replaced by their values. In a value \\0 stands for a space, and
        an environment variable stays by name, between two \\1."""
        def value(m: re.Match[str]) -> str:
            name = m.group(1) or m.group(2) or m.group(3)
            if not m.group(1) and name in self._variables:
                return self._variables[name]
            return "\1" + name.split("(")[0] + "\1"
        line = _VARIABLE.sub(value, line.replace("\\ ", "\0"))
        line = _INFO_SCRIPT.sub(lambda m: path.replace(" ", "\0"), line)
        found = 1
        while found:
            line, found = _FILE_COMMAND.subn(_file_command, line)
        return line


def files_read(obj_dir: str, work_dir: str) -> List[str]:
    """The files that the last run of each stage in a build folder read and that only its scripts name."""
    found: Set[str] = set()
    for path in glob.glob(os.path.join(glob.escape(obj_dir), ".*-last-run.json")):
        with contextlib.suppress(OSError, ValueError, KeyError, TypeError, AttributeError):
            with open(path) as f:
                data = json.load(f)
            run = data["runs"][data["last"]]
            found.update(_place(name, os.path.realpath(obj_dir), work_dir) for name in run["read"]
                         if name not in run["made"])
    return sorted(filter(os.path.isfile, found))


def _inputs(note: Dict[str, Any]) -> Dict[str, Any]:
    return {key: note.get(key) for key in ("finished", "settings", "read")}


def _note_path(record: str, prefix: str) -> str:
    folder, name = os.path.split(record)
    return os.path.join(folder, f".{os.path.splitext(name)[0]}.{prefix}-last-run.json")


def note_inside(run_dir: str, stage_tag: str) -> Path:
    """The file in which a run folder says which run it holds."""
    return Path(run_dir, f".{'syn' if stage_tag == 'synthesis' else stage_tag}-last-run.json")


def forget(record: str, stage_tag: str) -> None:
    """Let the settings in the record alone decide whether a stage runs, as another result took the place of its last
    run."""
    prefix = "syn" if stage_tag == "synthesis" else stage_tag
    with contextlib.suppress(OSError):
        os.unlink(_note_path(record, prefix))
    with contextlib.suppress(OSError):
        forget_settings_digest(Path(record), prefix)


class LastRun:
    """
    The note of one stage, and the watch over its coming run that writes the note anew. The files in fingerprinted
    are not noted, as the stage's settings hold their fingerprints. edited tells in words which of them, or of the RTL,
    is no longer as it was then.
    """

    def __init__(self, driver: Any, prefix: str, run_dir: str, record: str, fingerprinted: Iterable[str] = (),
                 edited: Callable[[], Optional[str]] = lambda: None) -> None:
        self.goes_on = False
        self._driver = driver
        self._prefix = prefix
        self._run_dir = os.path.abspath(run_dir)
        self._real_run_dir = os.path.realpath(run_dir)
        self._record = record
        self._edited = edited
        self._fingerprinted = {os.path.abspath(p) for p in fingerprinted}
        self._obj_dir = os.path.realpath(driver.obj_dir)
        self._work_dir = os.getcwd()
        self._environ = dict(os.environ)
        self._all_roots = fingerprints.path_roots(driver)
        self._roots = [r for r in self._all_roots if r[1] in ("<OBJ_DIR>", _WORK_DIR)]
        self._path = _note_path(record, prefix)
        self._note_inside = os.path.join(self._run_dir, f".{prefix}-last-run.json")
        self._settings = driver.database.settings_digests
        inside = self._real_run_dir.startswith(self._obj_dir + os.sep)
        self._folder = os.path.relpath(self._real_run_dir, self._obj_dir) if inside else self._real_run_dir
        self._last_folder, notes, self._forced = self._load()
        self._last_note: Dict[str, Any] = notes.get(self._last_folder, {})
        self._note: Dict[str, Any] = notes.get(self._folder, {})
        self._key: Optional[str] = None
        self._failure: Optional[str] = None
        self._start = 0
        self._noted = False
        self._ended = True
        self._at_start: Dict[str, Optional[Tuple[int, int]]] = {}
        self._read: Optional[Dict[str, str]] = None
        self._perhaps_read: Dict[str, str] = {}
        self._read_earlier: Dict[str, str] = {}
        self._read_for_cache: Dict[str, str] = {}
        self._earlier_results: Dict[str, Any] = self._note.get("results", {})
        self._wants_new_results = False
        self._writes: Set[str] = set()
        self._unwritten: List[str] = []
        self._tool: Any = None
        self._made: Set[str] = set((self._note or self._last_note).get("made", ()))

    def _load(self) -> Tuple[str, Dict[str, Dict[str, Any]], List[str]]:
        """The folder of the last run, the notes of all run folders, and the stage keys that force was called for."""
        try:
            with open(self._path) as f:
                data = json.load(f)
            if all(isinstance(n["results"], dict) and isinstance(n["read"], dict) and isinstance(n["made"], list)
                   and "finished" in n and "ended" in n for n in data["runs"].values()):
                return str(data["last"]), data["runs"], list(data.get("forced", ()))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        return "", {}, []

    @staticmethod
    def _write(path: str, content: Dict[str, Any]) -> None:
        tmp = f"{path}.{os.getpid()}.tmp"
        try:
            with open(tmp, "w") as f:
                json.dump(content, f, indent=1)
            os.replace(tmp, path)
        except OSError:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    def _save(self, finished: bool, results: Optional[Dict[str, Any]] = None) -> None:
        notes = {folder: note for folder, note in self._load()[1].items() if os.path.isdir(self._find(folder))}
        if finished:
            self._forced = [key for key in self._forced if key != self._key]
        read, earlier = self._read_for_cache if self._read is None else self._read, self._read_earlier
        if finished:
            read = {**earlier, **read}
        else:
            read = {**read, **earlier}
        note = {"finished": finished, "ended": self._ended, "settings": self._settings[0], "read": read,
                "made": sorted(self._made), "results": self._earlier_results if results is None else results}
        self._write(self._note_inside, _inputs(note))
        self._write(self._path, {"last": self._folder, "runs": {**notes, self._folder: note}, "forced": self._forced})

    def _name(self, path: str) -> str:
        """path as noted: from the build folder if it lies there or in a working folder around that, and from another
        working folder as <WORK_DIR>/..., as both folders may move. The same goes for a file beside the working folder,
        of which another checkout has its own."""
        path = _NOTED_VARIABLE.sub(self._variable, path)
        for root, token in self._roots:
            if path.startswith(root):
                real = os.path.join(os.path.realpath(root), "")
                if token == _WORK_DIR and not self._obj_dir.startswith(real):
                    return os.path.join(token, path[len(root):])
                return os.path.join(os.path.relpath(real, self._obj_dir), path[len(root):])
        if os.path.isabs(path) and not _UNKNOWN.search(path):
            shared = os.path.join(os.path.commonpath([path, self._work_dir]), "")
            home = os.path.join(os.path.realpath(os.path.expanduser("~")), "")
            if shared.count(os.sep) > 2 and not home.startswith(shared):
                name = os.path.join(_WORK_DIR, os.path.relpath(path, self._work_dir))
                return os.path.join(name, "") if path.endswith(os.sep) else name
        return path

    def _variable(self, match: re.Match[str]) -> str:
        """An environment variable in a name, or its value when a hook of this run has set it."""
        now = os.environ.get(match.group(1))
        return match.group() if now is None or now == self._environ.get(match.group(1)) else now

    def _find(self, name: str) -> str:
        return _place(name, self._obj_dir, self._work_dir)

    def _now(self, name: str) -> str:
        """The digest of what a note names: a file, or as $NAME the value that an environment variable had when this
        process began. A value that a hook gives it follows from what is fingerprinted."""
        if not _NOTED_VALUE.fullmatch(name):
            return _digest(self._find(name))
        value = fingerprints.tokenize_value(self._environ.get(name[1:]), self._all_roots)
        return "" if value is None else hashlib.sha256(value.encode("utf-8", "surrogateescape")).hexdigest()

    def _change(self, note: Dict[str, Any], run: str = "last") -> Optional[str]:
        """
        The first file that is not as the run of note found it, in words, or None. A file that is new or gone may be
        the work of the run itself if that was killed, and one that a run may have made may be gone at any time.
        """
        for name, digest in note.get("read", {}).items():
            path = self._find(name)
            now = self._now(name)
            if now != digest and ((now and digest) or (note["ended"] and (now or name not in note["made"]))):
                what = "has changed" if now and digest else "is new" if now else "is gone"
                return f"{name if _NOTED_VALUE.fullmatch(name) else path} {what} since the {run} {self._prefix} run"
        return None

    def _holds_another_run(self) -> bool:
        """Whether the run folder is not the one that its note is about, as when an old copy of it was put back."""
        try:
            with open(self._note_inside) as f:
                return bool(self._note) and json.load(f) != _inputs(self._note)
        except (OSError, ValueError):
            return False

    def reason_to_run(self) -> Optional[str]:
        """Why the stage has to run although its settings are unchanged, or None, also without any note."""
        if not self._last_folder:
            return None
        if self._last_folder != self._folder:
            return f"{self._prefix} is unchanged, but its last run was in {self._find(self._last_folder)}"
        if not self._note.get("finished"):
            return f"{self._prefix} is unchanged, but its last run did not finish"
        if self._note.get("settings") not in self._settings:
            return f"{self._prefix} is unchanged by its record, but its last run had other settings"
        if self._holds_another_run():
            return f"{self._prefix} is unchanged, but {self._run_dir} holds another run than the last one"
        change = self._change(self._note)
        if change is not None:
            return change
        if os.path.exists(os.path.join(self._run_dir, f"{self._prefix}-output.json")):
            for path in map(self._find, self._note["results"]):
                if not _has_content(path):
                    return f"{self._prefix} is unchanged, but {path} from its last run is missing or empty"
        return None

    def start_over_if_changed(self, stage_tag: str) -> None:
        """When a file that the last run in this folder read has changed, none of its checkpoints counts any more."""
        from hammer.vlsi import substep_resume
        self._wants_new_results = True
        change = self._change(self._note)
        if change is None and self._holds_another_run():
            change = f"{self._run_dir} holds another run than the last one"
        if change is None:
            return
        if not self._note["finished"] and substep_resume.is_enabled(self._driver):
            self._driver.log.warning(f"{change}, so {self._prefix} starts from its first step. To go on from a later "
                                     "step all the same, use --from_step.")
        substep_resume.clear_checkpoint_db(self._driver, stage_tag, rundir=self._run_dir)
        substep_resume.clean_checkpoints(self._run_dir)

    def force(self, stage_tag: str) -> None:
        """Take no result that the cache keeps for the present settings until a run with them has finished."""
        from hammer.vlsi import substep_resume
        key = substep_resume._stage_key(self._driver, stage_tag)
        last, runs, forced = self._load()
        if key is not None:
            self._forced = [*(k for k in forced if k != key), key][-20:]
            self._try(lambda: self._write(self._path, {"last": last, "runs": runs, "forced": self._forced}))

    def watch(self, tool: Any) -> None:
        """Note what the programs that tool starts from now on read, and whether they end well."""
        self._try(self._look_around)
        self._tool = tool
        command = tool.submit_command
        submit = command.submit

        def watched_submit(args: List[str], env: Dict[str, str], logger: Any,
                           cwd: Optional[str] = None) -> Tuple[str, int]:
            if len(args) == 2 and args[1].startswith("-"):
                # A program with one option and nothing else only tells its version.
                return submit(args, env, logger, cwd)
            self._try(lambda: self._before_command(args, os.path.abspath(cwd or os.getcwd())))
            try:
                output, code = submit(args, env, logger, cwd)
            finally:
                self._try(self._after_command)
            program = os.path.basename(args[0])
            if code != 0 and not (code == 1 and _ANSWERS.search(program)):
                self._failure = f"{program} ended with exit code {code}"
            return output, code
        command.submit = watched_submit

    def _look_around(self) -> None:
        """Note how things are before the run."""
        with tempfile.TemporaryFile(dir=self._obj_dir) as f:
            # A file server has a clock of its own, which gives the files their times.
            self._start = os.fstat(f.fileno()).st_ctime_ns
        if os.path.isdir(self._run_dir):
            for entry in os.listdir(self._run_dir):
                path = os.path.join(self._real_run_dir, entry)
                self._at_start[path] = _state(path)
        # The files of a copied folder, or of a result from the cache, have other times than those in the note.
        self._earlier_results = {name: list(_state(self._find(name)) or ()) for name in self._earlier_results}

    def _try(self, action: Callable[[], None]) -> None:
        """Do action. A run never fails because of its note: without one its settings alone decide about a skip."""
        try:
            action()
        except Exception as e:
            self._driver.log.warning(f"Could not note which files {self._prefix} reads ({e}).")
            if self._noted:
                # That note says what this run read and that it has not finished.
                return
            try:
                os.unlink(self._path)
            except OSError:
                pass

    def _before_command(self, args: Sequence[str], cwd: str) -> None:
        if self._read is None:
            self._read = {}
            if self.goes_on:
                self._read_earlier = dict((self._note or self._last_note).get("read", {}))
        by_name = any(self._read_earlier.values())
        config = self._driver.database.get_config()
        rtl = [os.path.abspath(p) for p in config.get(fingerprints.RTL_KEY) or [] if isinstance(p, str)]
        elaborated = re.fullmatch("[0-9a-f]{64}", str(config.get("vlsi.rtl_fingerprint_sha256"))) is not None
        files = _FilesNamed(self._run_dir, cwd, self._fingerprinted, {*rtl, *map(os.path.realpath, rtl)}, elaborated)
        files.add_command(args)
        self._writes |= files.written
        variables = fingerprints.EnvReads()
        for name, use in files.names.items():
            path = _expand(name)
            real = os.path.realpath(path)
            if real.startswith(self._real_run_dir + os.sep):
                # In its own run folder a run reads only what a script pulls in and what it did not just write itself.
                just_written = os.path.dirname(real) == self._real_run_dir and _state(real) != self._at_start.get(real)
                if not use & _PULLED_IN or just_written:
                    continue
            noted, digest = self._name(name), _digest(path)
            new = (_state(path) or (0, 0))[0] >= self._start
            if use == _WRITTEN or new:
                self._made.add(noted)
            if new and real.startswith(self._obj_dir + os.sep):
                # A hook of this run wrote it, so its text follows from what is fingerprinted.
                continue
            variables.file(path, self._prefix in ("drc", "lvs"))
            # The checkpoints of an earlier run hold what it read, until this one has finished.
            if self._read_earlier.get(noted) in (None, "", digest):
                self._read_earlier.pop(noted, None)
            # Unless the scripts only read it, a file that a run may have made is an output.
            output = noted in self._made and (use == 0 or use & _WRITTEN)
            (self._perhaps_read if output else self._read).setdefault(noted, digest)
            by_name = by_name or bool(use & _PULLED_IN) or (digest != "" and not output)
        if by_name:
            from hammer.vlsi import substep_resume
            substep_resume.keep_here(self._run_dir)
        self._read.update((f"${name}", self._now(f"${name}")) for name in variables.all_names())
        self._ended = False
        self._save(finished=False)
        self._noted = True

    def _after_command(self) -> None:
        """
        Forget what the program itself wrote or deleted. Of an input that changed meanwhile nobody knows what the
        program read, so the note has no content for it that a later one could equal, and the next call runs the stage
        again.
        """
        read = self._read = self._read or {}
        for name, digest in self._perhaps_read.items():
            if _digest(self._find(name)) == digest:
                read.setdefault(name, digest)
        self._perhaps_read = {}
        self._ended = True
        for name, digest in list(read.items()):
            path = self._find(name)
            now = self._now(name)
            if now != digest:
                self._made.add(name)
                read[name] = "edited"
                if not (now and digest) or os.path.realpath(path).startswith(self._real_run_dir + os.sep):
                    del read[name]
        self._save(finished=False)

    def cache_or_run(self, driver: Any, stage_tag: str, run_fn: Callable[[], Tuple[bool, Dict[str, Any]]],
                     accept: Callable[[], bool], force_local: bool = False,
                     **options: Any) -> Tuple[bool, Dict[str, Any]]:
        """pd_cache.cache_or_run, which here restores no result of other files and stores none of a failed program."""
        from hammer.vlsi import pd_cache, substep_resume
        if self._forced:
            self._key = substep_resume._stage_key(driver, stage_tag)

        def run() -> Tuple[bool, Dict[str, Any]]:
            success, output = run_fn()
            with contextlib.suppress(OSError):
                os.chdir(self._work_dir)
            old = self._old_results(output) if success else []
            self._unwritten = [path for path in old if os.path.realpath(path) in self._writes]
            if old:
                self._failure = self._failure or f"{self._prefix} wrote no new {old[0]}"
            stopped_before = getattr(self._tool, _WRITE_STEPS[self._prefix], None) is False
            if self._unwritten and self._unwritten[0] in self._main_results(output) and not stopped_before:
                # In an empty run folder the tool's plugin would miss this file.
                self._driver.log.error(f"{self._unwritten[0]} is still that of an earlier run.")
                return False, output
            if success and self._failure is None:
                self._failure = self._input_edited()
            return success, output

        def store() -> bool:
            if not accept() or self._failure is not None:
                return False
            read = {name: digest for name, digest in {**self._read_earlier, **(self._read or {})}.items()
                    if not self._in_run_folder(name) or _digest(self._find(name)) == digest}
            with open(os.path.join(self._run_dir, _STORED_LIST), "w") as f:
                json.dump(self._renamed({"read": read, "made": sorted(self._made)}), f)
            return True
        return pd_cache.cache_or_run(driver, stage_tag, run_fn=run, accept=store, refuse=self.other_files,
                                     force_local=force_local or self._key in self._forced, **options)

    def _input_edited(self) -> Optional[str]:
        """In words, an input that was edited during the run, so that nobody knows which text the program read."""
        try:
            return self._edited()
        except Exception as e:
            return f"Cannot read the inputs of {self._prefix} again ({e})"

    def _renamed(self, files: Dict[str, Any], back: bool = False) -> Dict[str, Any]:
        """files with the names that the cache keeps, which fit wherever a project and its build folder lie, or back."""
        names = [(self._name(root), token + "/") for root, token in self._all_roots]
        pairs = [(there, here) for here, there in names] if back else names

        def other(name: str) -> str:
            return next((new + name[len(old):] for old, new in pairs if name.startswith(old)), name)
        return {"read": {other(name): digest for name, digest in files["read"].items()},
                "made": [other(name) for name in files["made"]]}

    def _in_run_folder(self, name: str) -> bool:
        return os.path.realpath(self._find(name)).startswith(self._real_run_dir + os.sep)

    def other_files(self, archive: bytes) -> Optional[str]:
        """Why the result in archive, which the cache keeps, does not count here, or None: its run read other files."""
        from hammer.vlsi import pd_store
        content = pd_store.file_in_tar(archive, _STORED_LIST)
        stored = self._renamed(json.loads(content), back=True) if content else {"read": {}, "made": []}
        # The archive brings its files of the run folder, but what somebody edited there must not get lost.
        kept = self._note.get("read", {})
        read = {name: digest for name, digest in stored["read"].items()
                if not self._in_run_folder(name) or _digest(self._find(name)) not in ("", kept.get(name))}
        change = self._change({"read": read, "made": stored["made"], "ended": True}, run="cached")
        if change is None:
            self._read_for_cache = stored["read"]
            self._made.update(stored["made"])
        return change

    def _main_results(self, output: Dict[str, Any]) -> List[str]:
        return list(_strings(output.get({"syn": "synthesis.outputs.output_files",
                                         "par": "par.outputs.output_gds"}[self._prefix])))

    def _old_results(self, output: Dict[str, Any]) -> List[str]:
        """The results that were in the run folder before and that this run left as they were: of the netlist or layout,
        and of what else its scripts write. A tool may stop at an error and end with code 0 all the same."""
        if not self._wants_new_results or self._read is None:
            return []
        others = [path for key, value in output.items() if ".outputs." in key for path in _strings(value)
                  if os.path.realpath(path) in self._writes]
        return [path for path in [*self._main_results(output), *others] if self._is_old(path)]

    def _is_old(self, path: str) -> bool:
        real = os.path.realpath(path)
        if not real.startswith(self._real_run_dir + os.sep) or not os.path.isfile(path):
            return False
        state = _state_now(path)
        return state is not None and (self._at_start.get(real) == state
                                      or self._earlier_results.get(self._name(path)) == list(state))

    def _results(self, output: Dict[str, Any]) -> Dict[str, Any]:
        """What the run left behind: the files that a syn or par tool gives as its outputs, else all but logs."""
        if self._prefix in ("syn", "par"):
            paths = [p for key, value in output.items() if ".outputs." in key
                     for p in _strings(value) if os.path.isabs(p)]
        else:
            paths = [os.path.join(self._run_dir, n) for n in os.listdir(self._run_dir)
                     if not n.startswith((".", f"{self._prefix}-output")) and not _NO_INPUT.search(n)]
        return {self._name(p): _state(p) for p in sorted(paths) if _has_content(p)}

    def commit(self, output: Dict[str, Any]) -> None:
        """Record the stage as done, unless one of its programs ended with an error or it left its old result."""
        if self._failure is not None:
            self._driver.log.warning(f"{self._failure}, so {self._prefix} is not recorded as done and the next call "
                                     "runs it again.")
            self._driver.database.revert_rerun(stage=self._prefix, filename=self._record)
            # With an old time the first file leaves the next call the checkpoints of this run, and the second one makes
            # make run the stage again.
            outputs = ["output", "output-full"][:2 if self._unwritten else 1] if self._prefix in ("syn", "par") else []
            for name in outputs:
                with contextlib.suppress(OSError):
                    os.utime(os.path.join(self._run_dir, f"{self._prefix}-{name}.json"), (86400, 86400))
            return

        def finish() -> None:
            if self._read is not None:
                self._after_command()
            self._save(finished=True, results=self._results(output))
        self._try(finish)
        self._driver.database.commit_master_database()
