import json
import os
import re
import sys

import pytest

from hammer.vlsi import HammerDriver, HammerDriverOptions, submit_command


def _block(name, *signals) -> str:
    entries = "".join(f"      ({signal}\n         (T0 5) (T1 7) (TX 0)\n         (TC {toggles}) (IG 0)\n      )\n"
                      for signal, toggles in signals)
    return f"   (INSTANCE {name}\n     (NET\n{entries}     )\n   )\n"


VCS_WROTE = "(SAIFILE\n(DIVIDER / )\n(DURATION 12.00)\n(INSTANCE bench\n" + "".join([
    _block("first", ("q\\[1\\]", 1), ("q\\[0\\]", 2), ("state", 3), ("state", 4), ("state", 5), ("busy", 6)),
    _block("second", ("busy", 7), ("kind\\[1\\]", 8), ("kind\\[1\\]", 9), ("word\\[op\\]", 10), ("word\\[op\\]", 11)),
    _block("third", ("word\\[op\\]", 12))]) + ")\n)\n"


@pytest.mark.skipif(sys.platform == "win32", reason="runs a shell script in the place of the simulator")
@pytest.mark.parametrize("programs", [[], ["add.hex", "sub.hex"]])
@pytest.mark.parametrize("source, numbered", [("rtl", True), (None, False)])
def test_the_activity_file_has_the_names_of_the_netlist(tmp_path, monkeypatch, source, numbered, programs) -> None:
    """VCS writes an enum of three bits as the same name three times, the highest bit first."""
    monkeypatch.setattr(submit_command, "OUTPUT_WAIT_SECONDS", 0.0)
    (tmp_path / "top.v").write_text("module top(input clk); endmodule\n")
    (tmp_path / "wrote.saif").write_text(VCS_WROTE)
    for program in programs:
        (tmp_path / program).write_text("")
    (tmp_path / "project.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.sim_tool": "hammer.sim.vcs",
        "synopsys.synopsys_home": "/nowhere",
        "synopsys.SNPSLMD_LICENSE_FILE": "",
        "synopsys.MGLS_LICENSE_FILE": "",
        "sim.vcs.vcs_bin": sys.executable,
        "sim.inputs.top_module": "top",
        "sim.inputs.input_files": [str(tmp_path / "top.v")],
        "sim.inputs.level": "rtl",
        "sim.inputs.tb_name": "bench",
        "sim.inputs.execute_sim": True,
        "sim.inputs.benchmarks": [str(tmp_path / program) for program in programs],
        "sim.inputs.saif.mode": "full",
        **({"power.inputs.activity_from": source} if source else {}),
    }))
    driver = HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(tmp_path / "project.json")],
        log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "obj")))
    assert driver.load_sim_tool()
    sim = driver.sim_tool
    os.makedirs(sim.run_dir, exist_ok=True)
    with open(sim.simulator_executable_path, "w") as f:
        f.write(f"#!/bin/sh\ncp {tmp_path}/wrote.saif ucli.saif\n")
    os.chmod(sim.simulator_executable_path, 0o755)
    assert sim.run_simulation()
    assert sim.fill_outputs()
    assert len(sim.output_saifs) == max(len(programs), 1)
    for saif in sim.output_saifs:
        with open(saif) as f:
            text = f.read()
        if not numbered:
            assert text == VCS_WROTE
            continue
        assert re.findall(r"^ +\((\S+)$\n.*\n +\(TC (\d+)\)", text, re.M) == [
            (name.replace("[", "\\[").replace("]", "\\]"), toggles) for name, toggles in [
                ("q[1]", "1"), ("q[0]", "2"), ("state[2]", "3"), ("state[1]", "4"), ("state[0]", "5"), ("busy", "6"),
                ("busy", "7"), ("kind[1][1]", "8"), ("kind[1][0]", "9"), ("word[op][1]", "10"),
                ("word[op][0]", "11"), ("word[op]", "12")]]
        signal_name = re.compile(r"^      \(\S+$", re.M)
        assert signal_name.sub("", text) == signal_name.sub("", VCS_WROTE)
