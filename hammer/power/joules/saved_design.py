"""
All that goes into a design that Joules builds, to tell whether the one that it has saved is still the same. That is
known for the commands below, which read the files that they name and nothing else. A hook may add others.
"""
import hashlib
import os
import re
from typing import Dict, List, Tuple

from hammer.vlsi import fingerprints

# Commands that read files, and what these are.
_READS = {"read_libs": "library", "read_hdl": "rtl", "read_netlist": "rtl",
          "read_power_intent": "script", "read_sdc": "script"}
_FLAGS = ("-sv", "-infer_memory_cells", "-cpf", "-1801")
_WITH_VALUE = ("-define", "-domain", "-module")
_TCL = re.compile(r'[$\[\]{};"\\*?~]')

# Commands that read no file, and lines that do nothing but print.
_READS_NOTHING = re.compile(
    r'\s*(?:#(?:.*[^\\])?|puts "(?:[^"\\$\[]|\\.)*"|'
    r"set_db (?:/ \.)?(?!\w*(?:path|library|file))\w+ [\w.]+|"
    r"(?:set_multi_cpu_usage|elaborate|apply_power_intent|commit_power_intent|syn_power)(?: [\w.-]+)*|"
    r"write_db -all_root_attributes -to_file pre_\w+|ln -sfn pre_\w+ latest)?\s*")

# What a constraints or power file needs to bring in something else.
_SCRIPT_COMMENT = re.compile(r"(?m)^[ \t]*#.*$")
_BRINGS_IN = re.compile(r"(?m)(?:^|[;\[])[ \t]*(?:load|read)_?\w*\b|\benv\b|\s-(?:librar\w+|\w*files?)\b|"
                        r"(?:^|[\s;\[{])(?:source|include|open|exec|glob|eval|package|load\w*|read_sdc)(?=\s)")

_INCLUDE = re.compile(r'`include\s*(?:"([^"\n]+)"|<([^>\n]+)>|(`\w+))')
_DATA_FILE = re.compile(r'"([^"\s]+\.\w+)"')


class NotKnown(Exception):
    """Names a command or a file that may bring in something that only Joules knows."""


def digest(path: str) -> str:
    """What tells a file from another one, empty when it cannot be read."""
    try:
        st = os.stat(path)
        if st.st_size > fingerprints.CONTENT_HASH_LIMIT:
            return f"{st.st_size}:{st.st_mtime_ns}"
        return fingerprints.sha256_file(path)
    except OSError:
        return ""


def _text(path: str) -> str:
    try:
        with open(path, "rb") as f:
            data = f.read(fingerprints.CONTENT_HASH_LIMIT + 1)
    except OSError:
        raise NotKnown(path)
    if b"\0" in data or len(data) > fingerprints.CONTENT_HASH_LIMIT:
        raise NotKnown(path)
    return os.fsdecode(data)


def inputs(commands: str, run_dir: str) -> Dict[str, str]:
    """The digests of the commands and of every file that they read, also when another file includes it."""
    found = {"the commands": hashlib.sha256(commands.encode()).hexdigest()}
    files: List[Tuple[str, str]] = []
    for line in commands.splitlines():
        if _READS_NOTHING.fullmatch(line):
            continue
        name, *words = line.split()
        if name not in _READS or _TCL.search(line):
            raise NotKnown(line.strip()[:200])
        for before, word in zip([name, *words], words):
            if word in _FLAGS or word in _WITH_VALUE or before in _WITH_VALUE:
                continue
            path = os.path.join(run_dir, word)
            if word.startswith("-") or not os.path.isfile(path):
                raise NotKnown(f"{name} {word}")
            files.append((path, _READS[name]))
    seen = set()
    while files:
        path, kind = files.pop()
        if (path, kind) in seen:
            continue
        seen.add((path, kind))
        found[path] = found.get(path) or digest(path)
        if kind == "script" and _BRINGS_IN.search(_SCRIPT_COMMENT.sub("", _text(path))):
            raise NotKnown(path)
        if kind == "rtl" and found[path]:
            text = _text(path)
            folders = (run_dir, os.path.dirname(path))  # Where Joules looks for what a file includes.
            for quoted, angled, macro in _INCLUDE.findall(text):
                if macro:
                    raise NotKnown(path)
                name = os.path.expanduser(quoted or angled)
                files += [(os.path.join(folder, name), "rtl") for folder in folders]
            data = [os.path.join(folder, word) for word in set(_DATA_FILE.findall(text)) for folder in folders]
            files += [(place, "data") for place in data if os.path.isfile(place)]
    return found
