import json
import os
from types import MethodType

import pytest

from hammer.vlsi import HammerDriver, HammerDriverOptions, submit_command


def _driver(tmp_path, **settings) -> HammerDriver:
    (tmp_path / "top.v").write_text("module top(input clk); endmodule\n")
    (tmp_path / "project.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.sim_tool": "hammer.sim.vcs",
        "vlsi.inputs.power_spec_mode": "empty",
        "synopsys.synopsys_home": "/nowhere",
        "synopsys.SNPSLMD_LICENSE_FILE": "",
        "synopsys.MGLS_LICENSE_FILE": "",
        "cadence.cadence_home": "/nowhere",
        "cadence.CDS_LIC_FILE": "",
        "sim.inputs.level": "rtl",
        "sim.inputs.tb_name": "bench",
        "sim.inputs.tb_dut": "bench.dut",
        "power.inputs.level": "par",
        "power.inputs.database": "",
        **{f"{stage}.inputs.{key}": value for stage in ("timing", "power", "sim")
           for key, value in (("top_module", "top"), ("input_files", [str(tmp_path / "top.v")]))},
        **settings,
    }))
    return HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(tmp_path / "project.json")],
        log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "obj")))


def _program(path, body):
    path.write_text("#!/bin/sh\n" + body)
    path.chmod(0o755)
    return str(path)


RUNS_TO_THE_END = """for a; do case $a in *.tcl) script=$a;; esac; done
marker=$(sed -n 's/^close \\[open {\\(.*\\)} w\\]$/\\1/p' "$script")
: > "$marker"
"""
SCRIPT_FAILS = {
    "tempus": 'echo "**ERROR: (IMPSE-110): File timing.tcl line 29: errors out."\n',
    "voltus": 'echo "**ERROR: (IMPSE-110): File power.tcl line 29: errors out."\n',
    "joules": 'echo "Encountered problems processing file: joules.tcl"\n',
}


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch):
    monkeypatch.setattr(submit_command, "OUTPUT_WAIT_SECONDS", 0.0)


def _reports(tmp_path, monkeypatch, name, body) -> bool:
    """Run a timing or power stage whose script holds one command, with a program in the place of the tool."""
    kind = "timing" if name == "tempus" else "power"
    driver = _driver(tmp_path, **{f"vlsi.core.{kind}_tool": f"hammer.{kind}.{name}",
                                  f"{kind}.{name}.{name}_bin": _program(tmp_path / name, body)})
    assert getattr(driver, f"load_{kind}_tool")()
    tool = getattr(driver, f"{kind}_tool")

    def report(self) -> bool:
        self.append("report_something")
        return True
    methods = [MethodType(report, tool)] + ([tool.run_voltus] if name == "voltus" else [])
    monkeypatch.setattr(type(tool), "steps", property(lambda self: self.make_steps_from_methods(methods)))
    return getattr(driver, f"run_{kind}")()[0]


@pytest.mark.parametrize("name", ["tempus", "voltus", "joules"])
@pytest.mark.parametrize("ending, passes", [("end", True), ("failed", False), ("exit 0", False), ("exit 255", False)])
def test_a_report_stage_succeeds_only_when_the_tool_got_to_the_end_of_its_script(tmp_path, monkeypatch, capfd, name,
                                                                                 ending, passes) -> None:
    body = {"end": RUNS_TO_THE_END, "failed": SCRIPT_FAILS[name]}.get(ending, ending)
    assert _reports(tmp_path, monkeypatch, name, body) is passes
    assert (f"{name} stopped before the end of" in capfd.readouterr().out) is not passes


@pytest.mark.parametrize("name", ["tempus", "voltus", "joules"])
def test_the_end_of_an_earlier_run_does_not_count(tmp_path, monkeypatch, name) -> None:
    for body, passes in ((RUNS_TO_THE_END, True), (SCRIPT_FAILS[name], False), (RUNS_TO_THE_END, True)):
        assert _reports(tmp_path, monkeypatch, name, body) is passes


def _simulation(tmp_path, simulator, **settings) -> bool:
    simv = _program(tmp_path / "simulator", simulator)
    vcs = _program(tmp_path / "vcs", f'while [ "$1" != -o ]; do shift; done\ncp {simv} "$2"\n')
    driver = _driver(tmp_path, **{"sim.vcs.vcs_bin": vcs, **settings})
    assert driver.load_sim_tool()
    return driver.run_sim()[0]


FATAL = 'echo \'Fatal: "bench.sv", 14: bench: at time 20\'\n'
NO_LICENSE = 'echo "Cannot connect to the license server."\nexit 255\n'
KILLED = "kill -9 $$\n"
SCRIPT_STOPPED = 'echo "Error: script force_regs.ucli stopped at line 1"\n'


@pytest.mark.parametrize("simulator, passes", [
    ("echo done\n", True), (FATAL, True), (NO_LICENSE, False), (KILLED, False), (SCRIPT_STOPPED, False)])
def test_a_simulation_succeeds_only_when_it_ran(tmp_path, capfd, simulator, passes) -> None:
    assert _simulation(tmp_path, simulator) is passes
    assert ("did not run to its end" in capfd.readouterr().out) is not passes


@pytest.mark.parametrize("parallel", [0, 1, 3])
@pytest.mark.parametrize("bad, passes", [("none", True), ("second", False)])
def test_every_benchmark_has_to_run(tmp_path, bad, passes, parallel) -> None:
    benchmarks = []
    for name in ("first", "second", "third"):
        (tmp_path / name).write_text(name)
        benchmarks.append(str(tmp_path / name))
    simulator = f'for last; do :; done\necho ran > ran.txt\n[ "$(cat "$last")" = {bad} ] && exit 255\nexit 0\n'
    settings = {"sim.inputs.benchmarks": benchmarks, "sim.inputs.parallel_runs": parallel}
    assert _simulation(tmp_path, simulator, **settings) is passes
    for name in ("first", "second", "third"):
        assert os.path.isfile(tmp_path / "obj" / "sim-rundir" / name / "ran.txt")
