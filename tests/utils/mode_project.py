"""The mode command as it gets installed, and a small design with a Makefile to use it on."""
import importlib
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from tests.utils import fake_postgres

DRIVER = f"""#!{sys.executable}
import os
from hammer.vlsi import CLIDriver, HammerDriver, legacy_hammer
for name in ("run_synthesis", "run_par"):
    def spy(self, *args, _real=getattr(HammerDriver, name), _name=name, **kwargs):
        with open(os.environ["RUNS_LOG"], "a") as f:
            f.write(_name + (" plain" if legacy_hammer.is_legacy_hammer(self) else " sledge") + "\\n")
        return _real(self, *args, **kwargs)
    setattr(HammerDriver, name, spy)
CLIDriver().main()
"""

# As a chip project's Makefile does, it makes hammer.d again only when a config is newer.
MAKEFILE = """CONFS ?= tools.yml design.yml
OBJ_DIR ?= $(abspath build/top)
.PHONY: buildfile
buildfile: $(OBJ_DIR)/hammer.d
$(OBJ_DIR)/hammer.d: $(CONFS)
\t./driver $(foreach c,$(CONFS),-p $(c)) --obj_dir $(OBJ_DIR) build
-include $(OBJ_DIR)/hammer.d
"""

# In e2e/ and in Chipyard hammer.d is made again only when a config that make itself writes is newer.
MAKEFILES = {
    "depends-on-configs": MAKEFILE,
    "depends-on-a-made-config":
        MAKEFILE.replace("hammer.d: $(CONFS)", "hammer.d: $(OBJ_DIR)/made.yml").replace("c,$(CONFS)", "c,$(CONFS) $<")
        + "$(OBJ_DIR)/made.yml:\n\tmkdir -p $(@D)\n\techo 'vlsi.core.max_threads: 2' > $@\n",
    "depends-on-nothing": MAKEFILE.replace("hammer.d: $(CONFS)", "hammer.d:"),
}

BLOCKS = """vlsi.inputs.hierarchical:
  {top_module: top, mode: hierarchical, config_source: manual, manual_modules: [{top: [suba, subb]}],
   manual_placement_constraints: [], constraints: []}
"""


def entry_point(command: str) -> Tuple[str, str]:
    """The module and function that pyproject.toml installs as this command."""
    found = re.search(rf'^{command} = "(.+):(.+)"$', (fake_postgres.REPO / "pyproject.toml").read_text(), re.M)
    assert found, f"pyproject.toml installs no {command} command"
    return found.group(1), found.group(2)


def type_line(monkeypatch, line: str) -> int:
    """Run a command line in this process, from the function that its first word is installed as."""
    module, function = entry_point(line.split()[0])
    monkeypatch.setattr(sys, "argv", line.split())
    return getattr(importlib.import_module(module), function)()


def age(path: Path, seconds: float) -> None:
    """Move the time of this file, or of every file in this folder, this many seconds into the past."""
    for f in {f.resolve() for f in files_in(path)} if path.is_dir() else [path]:
        st = f.stat()
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns - int(seconds * 1e9)))


def settle(folder: Path) -> None:
    """Give every file in this folder one time in the past, whatever the clock did while make built them."""
    then = time.time() - 600
    for f in files_in(folder):
        os.utime(f, (then, then))


def files_in(folder: Path) -> Dict[Path, Tuple[int, bytes]]:
    """The time and content of every file below this folder."""
    return {f: (f.stat().st_mtime_ns, f.read_bytes()) for f in folder.rglob("*") if f.is_file()}


def made_build(obj_dir: Path, *configs: Any, one_stage: Any = None) -> Path:
    """The folder that buildfile makes for a build of these configs, and of one more that only syn reads."""
    obj_dir.mkdir(parents=True, exist_ok=True)
    given = "".join(f" {'' if str(c).startswith('-e ') else '-p '}{c}" for c in configs)
    recipes = [f"{given} --obj_dir {obj_dir} pcb",
               f"{given}{f' -p {one_stage}' if one_stage else ''} --obj_dir {obj_dir} syn",
               f" -p {obj_dir}/par-input.json --obj_dir {obj_dir} par"]
    (obj_dir / "hammer.d").write_text(
        "HAMMER_EXEC ?= /bin/false\nHAMMER_DEPENDENCIES ?= " + " ".join(str(c).split()[-1] for c in configs) + "\n\n"
        + "\n".join(f"stage{i}:\n\t$(HAMMER_EXEC) {recipe}\n" for i, recipe in enumerate(recipes)))
    return obj_dir


class Project:
    def __init__(self, root: Path, mode: str, makefile: str = MAKEFILE, blocks: bool = False) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        (root.parent / "mock").mkdir(exist_ok=True)
        (root / "top.v").write_text("module top(input a, output b); assign b = a; endmodule\n")
        fake_postgres.executable(root / "driver", DRIVER)
        (root / "Makefile").write_text(makefile)
        self.tools = root / "tools.yml"
        self.tools.write_text(f"# the tools\nvlsi.core.build_system: {mode}  # the flow\n"
                              "vlsi.core.synthesis_tool: hammer.synthesis.mocksynth\n"
                              "vlsi.core.par_tool: hammer.par.nop\n")
        (root / "design.yml").write_text(
            "vlsi.core.technology: hammer.technology.nop\n"
            + (BLOCKS if blocks else "vlsi.inputs.hierarchical.config_source: none\n")
            + "synthesis.inputs: {top_module: top, input_files: [top.v]}\n"
            f"synthesis.mocksynth.temp_folder: {root.parent}/mock\n")
        # An hour old, so a clock that steps back during a test never makes them look newer than what make builds.
        for source in root.iterdir():
            age(source, 3600)
        installed = root.parent / "bin"
        for name in ("mode", "sledgehammer"):
            module, function = entry_point(name)
            fake_postgres.executable(installed / name, f"#!{sys.executable}\nimport sys\nfrom {module} import "
                                                       f"{function}\nsys.exit({function}())\n")
        self.airflow = root.parent / "airflow"
        self.obj = root / "build" / "top"
        self.log = root.parent / "runs.log"
        self.env = {**os.environ, "AIRFLOW_HOME": str(self.airflow), "HAMMER_DB_CHECKPOINTS": "0",
                    "HAMMER_PD_CACHE": "0", "HAMMER_PD_CACHE_LEDGER": "0", "HOME": str(root.parent),
                    "PYTHONPATH": str(fake_postgres.REPO), "RUNS_LOG": str(self.log),
                    "PATH": os.pathsep.join([str(installed), os.path.dirname(sys.executable), os.environ["PATH"]])}
        for name in ("OBJ_DIR", "MAKEFLAGS", "MAKELEVEL", "SLEDGE_ENV_FILE", "SLEDGE_DRYRUN", "AIRFLOW_CTX_DAG_RUN_ID",
                     "HAMMER_AIRFLOW_RUN_ID", "HAMMER_DAGS_FOLDER", "AIRFLOW__CORE__DAGS_FOLDER", "LC_ALL"):
            self.env.pop(name, None)

    def type(self, line: str, cwd: Optional[Path] = None, **env: Any) -> str:
        """Run a command line in the design's directory, or in cwd; returns what it printed."""
        res = subprocess.run(["bash", "-c", line], cwd=cwd or self.root, env={**self.env, **env}, timeout=120,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        assert res.returncode == 0, res.stdout
        return res.stdout

    def dags(self) -> List[Path]:
        """The DAGs that are registered, each as the file in its build folder."""
        folder = self.airflow / "dags"
        return sorted(f.resolve() for f in folder.iterdir()) if folder.is_dir() else []

    def runs(self) -> List[str]:
        """The tools that ran, each with the mode it ran in."""
        return self.log.read_text().splitlines() if self.log.exists() else []
