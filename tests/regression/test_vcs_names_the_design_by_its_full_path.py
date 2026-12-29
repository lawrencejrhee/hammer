import json
import os
import sys
from pathlib import Path

import pytest

from hammer.vlsi import HammerDriver, HammerDriverOptions


@pytest.mark.parametrize("tb_name, tb_dut, path", [
    ("bench", "dut", "bench.dut"), ("bench", "chip.dut", "bench.chip.dut"), ("bench", "bench.dut", "bench.dut"),
    ("bench", "bench", "bench"), ("bench", "bench2.dut", "bench.bench2.dut"), ("", "dut", "dut")])
@pytest.mark.parametrize("level", ["rtl", "syn", "par"])
def test_the_simulator_gets_the_path_from_the_top(tmp_path, monkeypatch, level, tb_name, tb_dut, path) -> None:
    """The simulator starts in the first top module, which is the package when the files have one."""
    (tmp_path / "top.v").write_text("module top(input clk); endmodule\n")
    (tmp_path / "regs.json").write_text(json.dumps([{"path": "core/\\count_reg[1]", "pin": "Q"}]))
    (tmp_path / "cells.json").write_text("[]")
    (tmp_path / "project.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.sim_tool": "hammer.sim.vcs",
        "sim.vcs.vcs_bin": sys.executable,
        "sim.inputs.top_module": "top",
        "sim.inputs.input_files": [str(tmp_path / "top.v")],
        "sim.inputs.level": level,
        "sim.inputs.tb_name": tb_name,
        "sim.inputs.tb_dut": tb_dut,
        "sim.inputs.execute_sim": True,
        "sim.inputs.saif.mode": "full",
        "sim.inputs.gl_register_force_value": 0,
        "sim.inputs.all_regs": str(tmp_path / "regs.json"),
        "sim.inputs.seq_cells": str(tmp_path / "cells.json"),
    }))
    driver = HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(tmp_path / "project.json")],
        log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "obj")))
    assert driver.load_sim_tool()
    sim = driver.sim_tool
    os.makedirs(sim.run_dir, exist_ok=True)
    monkeypatch.setattr(sim, "run_executable", lambda *args, **kwargs: "")
    Path(sim.simulator_executable_path).write_text("")
    assert sim.write_gl_files()
    sim.run_simulation()
    commands = Path(sim.run_tcl_path).read_text().splitlines()
    assert f"power {path}" in commands and f"power -report ucli.saif 1e-9 {path}" in commands
    if level != "rtl":
        assert Path(sim.force_regs_file_path).read_text() == f"force -deposit {{{path}.core.\\count_reg[1] .Q}} 0\n"


@pytest.mark.parametrize("tool", ["voltus", "joules"])
@pytest.mark.parametrize("tb_dut, below_the_top", [
    ("dut", "dut"), ("chip.dut", "chip/dut"), ("bench.dut", "dut"), ("bench.chip.dut", "chip/dut"),
    ("bench2.dut", "bench2/dut"), ("bench", "bench")])
def test_the_power_tool_gets_the_top_only_once(tmp_path, tool, tb_dut, below_the_top) -> None:
    (tmp_path / "top.v").write_text("module top(input clk); endmodule\n")
    (tmp_path / "project.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.power_tool": f"hammer.power.{tool}",
        "vlsi.inputs.hierarchical.config_source": "none",
        "vlsi.inputs.power_spec_mode": "empty",
        "vlsi.inputs.mmmc_corners": [{"name": "tt", "type": "extra", "voltage": "1.8 V", "temp": "25 C"}],
        "vlsi.inputs.clocks": [{"name": "clk", "path": "clk", "period": "10 ns"}],
        "power.inputs.level": "par",
        "power.inputs.database": "",
        "power.inputs.top_module": "top",
        "power.inputs.input_files": [str(tmp_path / "top.v")],
        "power.inputs.tb_name": "bench",
        "power.inputs.tb_dut": tb_dut,
        "power.inputs.saifs": [str(tmp_path / "ucli.saif")],
        "power.voltus.analyses": ["average"],
    }))
    driver = HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(tmp_path / "project.json")],
        log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "obj")))
    assert driver.load_power_tool()
    assert (driver.power_tool.tb_name, driver.power_tool.tb_dut.replace(".", "/")) == ("bench", below_the_top)
