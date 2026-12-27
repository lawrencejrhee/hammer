"""mocksynth that saves its steps like Genus: pre_<step> between two steps, a log line for it, and it starts from it."""
import json
import os
from pathlib import Path
from typing import List

import pytest

from hammer.synthesis.mocksynth import MockSynth
from hammer.vlsi import CLIDriver, rtl_check
from hammer.vlsi.substep_resume import MARKER_NAME

STEPS = ["step1", "step2", "step3", "step4"]


def _fixed_digest(paths, include_dirs=(), defines=(), top_module=None):
    return "0" * 64, []


class SynFlow:
    """syn on the command line in root. runs lists the steps of each start of the tool, dies_in names the step it dies
    in, interrupted_in the one in which somebody types Ctrl-C, and each database and the result list the steps and the
    my.knob they were made with."""

    def __init__(self, root: Path, monkeypatch) -> None:
        self.root = root
        self.rundir = root / "obj" / "syn-rundir"
        self.dies_in = ""
        self.interrupted_in = ""
        self.now = 1000000000
        self.runs: List[List[str]] = []
        self.made_with: List[str] = []
        for name in ("HAMMER_PD_CACHE", "HAMMER_AIRFLOW_DESIGN", "HAMMER_AIRFLOW_RUN_ID", "AIRFLOW_CTX_DAG_RUN_ID",
                     "HAMMER_SUBSTEP_RESUME", "HAMMER_CHECKPOINT_STREAM"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "0")
        monkeypatch.setattr(rtl_check, "digest_units", _fixed_digest)
        monkeypatch.setattr(rtl_check, "digest_files", _fixed_digest)
        flow = self

        def do_pre_steps(tool, first_step) -> bool:
            flow.stamp(flow.rundir / MARKER_NAME)
            flow.stamp(flow.rundir / "syn-output.json")
            flow.runs.append([])
            flow.made_with = []
            flow.open_log()
            if first_step.name != STEPS[0]:
                flow.made_with = (flow.rundir / f"pre_{first_step.name}").read_text().split()
            return True

        def do_between_steps(tool, prev, next) -> bool:
            flow.save(next.name, flow.made_with)
            return True

        def step(name):
            def run(tool) -> bool:
                flow.runs[-1].append(name)
                flow.made_with.append(f"{name}={tool.get_setting('my.knob')}")
                if name == flow.interrupted_in:
                    raise KeyboardInterrupt
                if name == flow.dies_in or not flow.can_run(name):
                    return False
                if name == STEPS[-1]:
                    (flow.rundir / "result.txt").write_text(" ".join(flow.made_with))
                return True
            run.__name__ = name
            return run

        monkeypatch.setattr(MockSynth, "do_pre_steps", do_pre_steps)
        monkeypatch.setattr(MockSynth, "do_between_steps", do_between_steps)
        for name in STEPS:
            monkeypatch.setattr(MockSynth, name, step(name))

    def can_run(self, name: str) -> bool:
        return True

    def open_log(self) -> None:
        """Each start of the tool makes a new log, genus.log, genus.log1 and so on."""
        taken = len(list(self.rundir.glob("genus.log*")))
        self.log = self.rundir / f"genus.log{taken or ''}"
        self.log.write_text(f"started at {self.now}\n")
        self.stamp(self.log)

    def save(self, step: str, made_with: List[str]) -> None:
        (self.rundir / f"pre_{step}").write_text(" ".join(made_with))
        self.stamp(self.rundir / f"pre_{step}")
        with open(self.log, "a") as f:
            f.write(f"Finished exporting design database to file 'pre_{step}' for 'top'\n")
        self.stamp(self.log)

    def stamp(self, path: Path) -> None:
        """Files get rising times in the order of the flow, whatever the computer's clock does."""
        self.now += 1
        if path.exists():
            os.utime(path, (self.now, self.now))

    def syn(self, *flags: str, knob: int = 1, **settings) -> int:
        rtl = self.root / "top.v"
        rtl.write_text("module top(input a, output b); assign b = a; endmodule\n")
        config = self.root / "config.json"
        config.write_text(json.dumps(dict({
            "vlsi.core.technology": "hammer.technology.nop",
            "vlsi.core.synthesis_tool": "hammer.synthesis.mocksynth",
            "vlsi.inputs.hierarchical.config_source": "none",
            "synthesis.inputs.top_module": "top",
            "synthesis.inputs.input_files": [str(rtl)],
            "my.knob": knob,
        }, **settings)))
        with pytest.raises(SystemExit) as cm:
            CLIDriver().main(args=["syn", *flags, "-p", str(config), "-o", str(self.root / "out.json"),
                                   "--obj_dir", str(self.root / "obj"), "--log", str(self.root / "log.txt")])
        return cm.value.code

    def result(self) -> List[str]:
        return (self.rundir / "result.txt").read_text().split()


def full(knob: int = 1) -> List[str]:
    """What a result holds that was made from the first step on."""
    return [f"{name}={knob}" for name in STEPS]
