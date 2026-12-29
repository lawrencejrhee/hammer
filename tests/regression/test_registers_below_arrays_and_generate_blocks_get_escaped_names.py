import json
from pathlib import Path

import pytest

from hammer.vlsi import HammerDriver, HammerDriverOptions


def _driver(tmp_path, **settings) -> HammerDriver:
    (tmp_path / "top.v").write_text("module top(input clk); endmodule\n")
    (tmp_path / "project.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.inputs.hierarchical.config_source": "none",
        "vlsi.inputs.power_spec_mode": "empty",
        **settings,
    }))
    return HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(tmp_path / "project.json")],
        log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "obj")))


def _names(tmp_path, registers, blocks=None):
    """The names that synthesis writes for the registers of the top and for those of its blocks."""
    child = tmp_path / "tile"
    child.mkdir()
    (child / "find_regs_paths.json").write_text(json.dumps([
        {"path": "state_reg", "pin": "Q"}, {"path": "\\gen[1].q_reg\\", "pin": "Q"}]))
    ilm = {"dir": str(child / "tileILMDir"), "data_dir": "", "module": "tile", "lef": "", "gds": "", "netlist": "",
           "sim_netlist": "", "sdcs": []}
    driver = _driver(tmp_path, **{
        "vlsi.core.synthesis_tool": "hammer.synthesis.genus",
        "synthesis.inputs.top_module": "top",
        "synthesis.inputs.input_files": [str(tmp_path / "top.v")],
        "vlsi.inputs.hierarchical.mode": "top" if blocks else "flat",
        "vlsi.inputs.ilms": [ilm] if blocks else [],
        "par.outputs.output_ilms": [ilm] if blocks else []})
    assert driver.load_synthesis_tool()
    path = tmp_path / "find_regs_paths.json"
    path.write_text(json.dumps([f"{name}/Q" for name in registers]))
    (tmp_path / "find_child_modules.json").write_text(json.dumps({"tile": blocks or []}))
    assert driver.syn_tool.process_reg_paths(str(path))
    return [register["path"] for register in json.loads(path.read_text())]


@pytest.mark.parametrize("name, escaped", [
    ("core/run_reg", "core/run_reg"),
    ("core/count_reg[1]", "core/\\count_reg[1]"),
    ("cells[0]/state_reg", "\\cells[0]\\/state_reg"),
    ("core/cells[0]/count_reg[1]", "core/\\cells[0]\\/\\count_reg[1]"),
    ("cells[1]/inner[0]/state_reg", "\\cells[1]\\/\\inner[0]\\/state_reg"),
    ("gen[0].cell/state_reg", "\\gen[0].cell\\/state_reg"),
    ("cells[1]/gen[0].q_reg[1]", "\\cells[1]\\/\\gen[0].q_reg[1]\\"),
])
def test_an_instance_in_an_array_is_escaped_like_one_in_a_generate_block(tmp_path, name, escaped) -> None:
    assert _names(tmp_path, [name]) == [escaped]


@pytest.mark.parametrize("block, escaped", [
    ("tile0", "tile0"), ("core/tile0", "core/tile0"), ("tiles[1]", "\\tiles[1]\\"), ("gen[0].tile", "\\gen[0].tile\\"),
    ("cores[1]/gen.tile", "\\cores[1]\\/\\gen.tile\\"),
    ("chip/cores[1]/tile0", "chip/\\cores[1]\\/tile0"),
])
def test_the_registers_of_a_block_follow_its_escaped_name(tmp_path, block, escaped) -> None:
    assert _names(tmp_path, ["run_reg"], [block, "other"]) == [
        "run_reg", f"{escaped}/state_reg", f"{escaped}/\\gen[1].q_reg\\", "other/state_reg", "other/\\gen[1].q_reg\\"]


@pytest.mark.parametrize("blocks", [None, []], ids=["flat", "top"])
def test_the_list_of_a_design_without_registers_is_empty(tmp_path, blocks) -> None:
    write_text = Path.write_text
    with pytest.MonkeyPatch.context() as m:
        # As the tool prints it.
        m.setattr(Path, "write_text", lambda path, text: write_text(path, "[\n]\n" if text == "[]" else text))
        assert _names(tmp_path, [], blocks) == []


@pytest.mark.parametrize("kind", ["syn", "par"])
def test_a_list_that_an_interrupted_run_left_gets_its_form_later(tmp_path, kind) -> None:
    driver = _driver(tmp_path, **{
        "vlsi.core.synthesis_tool": "hammer.synthesis.genus",
        "vlsi.core.par_tool": "hammer.par.innovus",
        "synthesis.inputs.top_module": "top",
        "synthesis.inputs.input_files": [str(tmp_path / "top.v")],
        "par.inputs.top_module": "top",
        "par.inputs.input_files": [str(tmp_path / "top.v")],
        "par.inputs.gds_merge": False,
        "vlsi.inputs.ilms": []})
    assert driver.load_synthesis_tool() if kind == "syn" else driver.load_par_tool()
    tool = driver.syn_tool if kind == "syn" else driver.par_tool
    path = Path(tool.run_dir) / "find_regs_paths.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(["core/count_reg[1]/Q"]))
    path.with_name("find_regs_cells.json").write_text("[]")
    for _ in range(2):
        assert tool.fill_outputs()
        assert json.loads(path.read_text()) == [{"path": "core/\\count_reg[1]", "pin": "Q"}]


def test_vcs_gets_the_escaped_names(tmp_path) -> None:
    (tmp_path / "cells.json").write_text("[]")
    names = _names(tmp_path, ["cells[0]/count_reg[1]"], ["gen[0].tile"])
    (tmp_path / "regs.json").write_text(json.dumps([{"path": name, "pin": "Q"} for name in names]))
    driver = _driver(tmp_path, **{
        "vlsi.core.sim_tool": "hammer.sim.vcs",
        "sim.inputs.top_module": "top",
        "sim.inputs.input_files": [str(tmp_path / "top.v")],
        "sim.inputs.level": "syn",
        "sim.inputs.tb_name": "bench",
        "sim.inputs.tb_dut": "dut",
        "sim.inputs.gl_register_force_value": 0,
        "sim.inputs.all_regs": str(tmp_path / "regs.json"),
        "sim.inputs.seq_cells": str(tmp_path / "cells.json")})
    assert driver.load_sim_tool(run_dir=str(tmp_path))
    assert driver.sim_tool.write_gl_files()
    with open(driver.sim_tool.force_regs_file_path) as f:
        assert set(f.read().splitlines()) == {
            "force -deposit {bench.dut.\\cells[0]\\.\\count_reg[1] .Q} 0",
            "force -deposit {bench.dut.\\gen[0].tile\\.state_reg .Q} 0",
            "force -deposit {bench.dut.\\gen[0].tile\\.\\gen[1].q_reg\\ .Q} 0"}
