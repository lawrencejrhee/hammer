"""Which mode a build is in: what vlsi.core.build_system is in the project configs that its hammer.d lists.

Kept free of hammer.vlsi, so the sledgehammer commands can ask without loading all of it.
"""
import os
import re
from pathlib import Path
from typing import List, Optional, Sequence

KEY = "vlsi.core.build_system"

_OTHER_NAMES = {"airflow": "sledgehammer", "legacy": "make"}
# How hammer.d and the DAG name the files that one stage writes for the next.
_HANDED_ON = ("-input.json", "-output-full.json")
# A recipe in hammer.d: its configs and its build folder, either of which can have a space in its name.
_RECIPE = re.compile(r"^\t\$\(HAMMER_EXEC\) (.*?)(?: \$\(HAMMER_EXTRA_ARGS\).*)? --obj_dir (.+) \S+$", re.M)
_CONFIG = re.compile(r"-([ep]) (.+?)(?= +-[ep] |\s*$)")


def known_name(mode: object) -> str:
    """The mode without its older names: airflow is sledgehammer, and legacy is make."""
    return _OTHER_NAMES.get(str(mode), str(mode))


def _is_one_folder(one: str, other: str) -> bool:
    """Whether both paths lead to one folder, which they also do through a link or a second mount."""
    return os.path.exists(one) and os.path.exists(other) and os.path.samefile(one, other)


def is_handed_on(path: str, obj_dir: str) -> bool:
    """Whether path is a file that a stage of the build in obj_dir writes for a later one."""
    return path.endswith(_HANDED_ON) \
        and any(_is_one_folder(str(d), obj_dir) for d in Path(os.path.abspath(path)).parents)


def moved_from(obj_dir: str) -> str:
    """The folder that the build in obj_dir was made in, if it was copied or moved here from there; else nothing."""
    found = _RECIPE.search(Path(obj_dir, "hammer.d").read_text())
    was = found.group(2) if found else obj_dir
    return "" if _is_one_folder(was, obj_dir) else was


def _in_its_place(path: str, was: str, now: str) -> str:
    """Where a config is now that its build, which was made in the folder was, is in the folder now.

    That is the place it had as seen from the build. When this project has no such folder, a config from outside the
    project that the build came from has stayed where it is."""
    there = os.path.normpath(os.path.join(now, os.path.relpath(path, was)))
    up = os.path.relpath(os.getcwd(), now)  # Such as ../.. when the command is typed in the project of the build.
    project = os.path.normpath(os.path.join(was, up)) if not up.strip("./") else was
    return there if os.path.isdir(os.path.dirname(there)) or path.startswith(os.path.join(project, "")) else path


def config_lists(obj_dir: str) -> List[List[str]]:
    """The configs of each stage that starts from the project's own ones, in the order Hammer reads them.

    They come from the hammer.d that buildfile writes in obj_dir in every mode. The first list is the project's
    configs; another one also has the configs that vlsi.core.stage_configs gives to one stage. For a build that was
    copied or moved here with its project, they are the files of this project, not those of the one it came from."""
    lists: List[List[str]] = []
    was, now = moved_from(obj_dir), os.path.realpath(obj_dir)
    for given, _ in _RECIPE.findall(Path(obj_dir, "hammer.d").read_text()):
        named = [(flag, _in_its_place(path, was, now) if was else path) for flag, path in _CONFIG.findall(given)]
        paths = [path for flag, path in named if flag == "e"] + [path for flag, path in named if flag == "p"]
        if paths not in lists and not any(is_handed_on(path, obj_dir) for path in paths):
            lists.append(paths)
    return lists


def mode_of(configs: Sequence[str]) -> Optional[str]:
    """The mode that these files, read in this order, put a build in; "none" when no file sets it.

    None when the files alone do not tell, because a vlsi.core.build_system_meta makes it depend on other settings."""
    from hammer.config import load_config_from_string
    mode: object = "none"
    for config in configs:
        path = Path(config)
        text = path.read_text()
        if "build_system" in text:
            settings = load_config_from_string(text, config.endswith(".yml"), str(path.resolve().parent))
            if KEY + "_meta" in settings:
                return None
            mode = settings.get(KEY, mode)
    return known_name(mode)
