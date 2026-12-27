"""A design whose syn, par, drc and lvs each start a small program with a script, as the real tools do."""
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Tuple

import pytest

from hammer.drc.nop import NopDRC
from hammer.lvs.nop import NopLVS
from hammer.par.nop import NopPlaceAndRoute
from hammer.synthesis.mocksynth import MockSynth
from hammer.vlsi import CLIDriver, HammerTool
from tests.utils.fake_postgres import executable
from tests.utils.mode_project import age

RESULT = {"syn": "top.mapped.v", "par": "top.gds", "drc": "top.rpt", "lvs": "top.rpt"}
PROGRAM = """#!/bin/sh
here=$(dirname "$0")
echo start >> "$here/starts.log"
. "$here/does.sh"
"""
RESULTS = "for f in top.mapped.v top.gds top.rpt; do echo made > $f; done\n"


class ProgramFlow:
    def __init__(self, root: Path, monkeypatch, capsys, **settings: Any) -> None:
        """root becomes the working directory. script is what a stage gives its program, does what the program does."""
        self.root, self.obj, self.capsys = root, root / "obj", capsys
        self.script_name, self.script, self.does = "run.tcl", "", RESULTS
        self.command = ["PROGRAM", "-f", "SCRIPT"]
        self.edited = 0
        root.mkdir(exist_ok=True)
        for name, value in {"HAMMER_DB_CHECKPOINTS": "0", "HAMMER_PD_CACHE": "0", "HAMMER_PD_CACHE_LEDGER": "0",
                            "SLANG_BIN": "/no/slang"}.items():
            monkeypatch.setenv(name, value)
        for name in ("HAMMER_AIRFLOW_DESIGN", "HAMMER_AIRFLOW_RUN_ID", "AIRFLOW_CTX_DAG_RUN_ID",
                     "HAMMER_SUBSTEP_RESUME", "MAKEFLAGS"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.chdir(root)
        executable(root / "program", PROGRAM)
        self.write("top.v", "module top(input a, output b); assign b = a; endmodule\n")
        self.write("top.gds", "layout\n")
        self.settings = {
            "vlsi.core.technology": "hammer.technology.nop", "vlsi.core.build_system": "make",
            "vlsi.core.synthesis_tool": "hammer.synthesis.mocksynth", "vlsi.core.par_tool": "hammer.par.nop",
            "vlsi.core.drc_tool": "hammer.drc.nop", "vlsi.core.lvs_tool": "hammer.lvs.nop",
            "vlsi.inputs.hierarchical.config_source": "none",
            "synthesis.inputs": {"top_module": "top", "input_files": ["top.v"]},
            "par.inputs": {"top_module": "top", "input_files": ["top.v"]},
            "drc.inputs": {"top_module": "top", "layout_file": "top.gds"},
            "lvs.inputs": {"top_module": "top", "layout_file": "top.gds", "schematic_files": ["top.v"]}, **settings}

        def start_program(x: HammerTool) -> bool:
            return self.start_program(x)
        self.steps = [HammerTool.make_step_from_function(start_program)]
        for tool in (MockSynth, NopPlaceAndRoute, NopDRC, NopLVS):
            monkeypatch.setattr(tool, "steps", property(lambda _: list(self.steps)), raising=False)
            monkeypatch.setattr(tool, "fill_outputs", _outputs_of_the_program(tool.fill_outputs))

    def write(self, name: str, text: str) -> Path:
        """A source file of the design. It is an hour old, so a clock that steps back never makes it look new."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        age(path, 3600)
        self.edited = max(self.edited, path.stat().st_ctime_ns)
        return path

    def start_program(self, x: HammerTool) -> bool:
        script = executable(Path(x.run_dir) / self.script_name, self.script)
        paths = {"PROGRAM": str(self.root / "program"), "SCRIPT": str(script)}
        x.run_executable([paths.get(word, word) for word in self.command], cwd=x.run_dir)
        return True

    def run(self, stage: str, *flags: str, code: int = 0) -> Tuple[int, str]:
        """How many programs this call of a stage started, and what it printed."""
        self.write("does.sh", self.does)
        while self.write("config.json", json.dumps(self.settings)).stat().st_ctime_ns < self.edited:
            # A clock that has stepped back has to pass the last edit first.
            time.sleep(0.1)
        before = self.starts()
        self.capsys.readouterr()
        with pytest.raises(SystemExit) as end:
            CLIDriver().main(args=[stage, *flags, "-p", "config.json", "-o", str(self.root / "out.json"),
                                   "--obj_dir", str(self.obj), "--log", str(self.root / "hammer.log")])
        out = re.sub(r"\x1b\[[0-9;]*m", "", self.capsys.readouterr().out)
        assert end.value.code == code, out
        return self.starts() - before, out

    def starts(self) -> int:
        log = self.root / "starts.log"
        return len(log.read_text().splitlines()) if log.exists() else 0

    def result(self, stage: str) -> Path:
        return self.obj / f"{stage}-rundir" / RESULT[stage]


def _outputs_of_the_program(real):
    def fill_outputs(self) -> bool:
        done = real(self)
        if isinstance(self, MockSynth):
            self.output_files = [os.path.join(self.run_dir, RESULT["syn"])]
        elif isinstance(self, NopPlaceAndRoute):
            self.output_gds = os.path.join(self.run_dir, RESULT["par"])
        return done
    return fill_outputs
