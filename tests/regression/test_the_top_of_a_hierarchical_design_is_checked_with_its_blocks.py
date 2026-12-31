import json
import os

import pytest

from hammer.vlsi import HammerDriver, HammerDriverOptions

VIEWS = ["ss.setup_view", "ff.hold_view"]
PYTHON = {"par.innovus.version": "251", "par.innovus.use_python": True}


def _ilm(name):
    return {"dir": f"/{name}/ILMDir", "data_dir": f"/{name}/ILMDir/mmmc", "module": name,
            "lef": f"/{name}/{name}ILM.lef", "gds": f"/{name}/{name}.gds", "netlist": f"/{name}/{name}.lvs.v",
            "sim_netlist": f"/{name}/{name}.sim.v", "sdcs": [f"/{name}/{name}.core.sdc"]}


def _driver(tmp_path, mode="top", **settings) -> HammerDriver:
    (tmp_path / "top.v").write_text("module top(input clk); endmodule\n")
    blocks = [] if mode == "flat" else [_ilm("inner"), _ilm("block")]
    (tmp_path / "project.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.synthesis_tool": "hammer.synthesis.genus",
        "vlsi.core.par_tool": "hammer.par.innovus",
        "vlsi.core.timing_tool": "hammer.timing.tempus",
        "vlsi.core.formal_tool": "hammer.formal.conformal",
        "vlsi.core.sim_tool": "hammer.sim.vcs",
        "vlsi.core.power_tool": "hammer.power.joules",
        "vlsi.inputs.hierarchical.config_source": "none",
        "vlsi.inputs.hierarchical.mode": mode,
        "vlsi.inputs.ilms": blocks,
        "vlsi.inputs.power_spec_mode": "auto",
        "vlsi.inputs.power_spec_type": "cpf",
        "vlsi.inputs.mmmc_corners": [
            {"name": "ss", "type": "setup", "voltage": "1.6 V", "temp": "100 C"},
            {"name": "ff", "type": "hold", "voltage": "1.95 V", "temp": "-40 C"}],
        "par.outputs.output_ilms": [],
        **{f"{stage}.inputs.{key}": value for stage in ("synthesis", "par", "timing", "formal", "sim", "power")
           for key, value in (("top_module", "top"), ("input_files", [str(tmp_path / "top.v")]))},
        **settings,
    }))
    return HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(tmp_path / "project.json")],
        log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "obj")))


def _timing_script(tmp_path, **settings):
    driver = _driver(tmp_path, **settings)
    assert driver.load_timing_tool()
    tool = driver.timing_tool
    os.makedirs(tool.run_dir, exist_ok=True)
    assert tool.init_design()
    return [line for line in tool.output if not line.startswith("puts ")]


def _positions(script, *starts):
    return [next(i for i, line in enumerate(script) if line.startswith(start)) for start in starts]


SPEFS = {"timing.inputs.spefs": ["/par/top.ss.par.spef", "/par/top.ff.par.spef"]}


def test_tempus_opens_the_blocks_after_the_wires_of_the_top_and_before_its_power_intent(tmp_path) -> None:
    script = _timing_script(tmp_path, **SPEFS)
    order = _positions(script, "read_physical", "set_ilm -cell inner", "set_ilm -cell block", "init_design",
                       "read_spef", "read_ilm", "flatten_ilm", "read_power_intent", "commit_power_intent")
    assert order == sorted(order)
    assert max(i for i, line in enumerate(script) if line.startswith("read_spef")) < order[5]
    assert "/block/blockILM.lef" in script[order[0]] and "/inner/innerILM.lef" in script[order[0]]


def test_the_constraints_and_the_built_clock_tree_apply_to_the_open_blocks(tmp_path) -> None:
    sdcs = [str(tmp_path / f"{view}.sdc") for view in VIEWS]
    for sdc in sdcs:
        with open(sdc, "w") as f:
            f.write("create_clock clk\nset_propagated_clock clk\n")
    script = _timing_script(tmp_path, **SPEFS, **{"timing.inputs.post_par_sdcs": sdcs})
    run_dir, files = tmp_path / "obj" / "timing-rundir", "[get_db constraint_mode:my_constraint_mode .sdc_files]"
    update = "update_constraint_mode -name my_constraint_mode"
    order = [script.index(f"{update} -sdc_files [concat {files} {run_dir}/clock_tree.sdc]"),
             script.index(f"{update} -ilm_sdc_files {files}"), *_positions(script, "init_design")]
    assert order == sorted(order)
    assert (run_dir / "clock_tree.sdc").read_text().splitlines()[-1] == "set_propagated_clock clk"
    for view in VIEWS:
        assert f"update_analysis_view -name {view} -latency_file {run_dir}/{view}.clock_latency.sdc" in script


def test_without_them_the_common_constraints_apply_to_the_open_blocks(tmp_path) -> None:
    script = _timing_script(tmp_path, **SPEFS)
    update = ("update_constraint_mode -name my_constraint_mode "
              "-ilm_sdc_files [get_db constraint_mode:my_constraint_mode .sdc_files]")
    assert script[1 + _positions(script, "read_mmmc")[0]] == update


@pytest.mark.parametrize("mode, settings", [("top", {}), ("hierarchical", {}), ("flat", {}), ("flat", SPEFS)])
def test_a_netlist_that_holds_everything_needs_no_ilm(tmp_path, mode, settings) -> None:
    script = _timing_script(tmp_path, mode=mode, **settings)
    assert not [line for line in script if "ilm" in line.lower()]
    order = _positions(script, "read_netlist", "read_power_intent", "commit_power_intent", "init_design")
    assert order == sorted(order)


@pytest.mark.parametrize("mode", ["top", "hierarchical", "leaf", "flat"])
def test_timing_after_synthesis_reads_the_netlist_that_holds_the_interface_of_the_blocks(tmp_path, monkeypatch,
                                                                                         mode) -> None:
    driver = _driver(tmp_path, mode=mode)
    assert driver.load_synthesis_tool()
    tool = driver.syn_tool
    monkeypatch.setattr(type(tool).__mro__[1], "export_config_outputs", lambda self: {
        "synthesis.outputs.output_files": ["/syn/closed.v"], "synthesis.inputs.top_module": "top"})
    tool.output_sdc = tool.output_seq_cells = tool.output_all_regs = "x"
    timing_in = HammerDriver.synthesis_output_to_timing_input(tool.export_config_outputs())
    nonleaf = mode in ("top", "hierarchical")
    assert timing_in is not None
    assert timing_in["timing.inputs.input_files"] == [f"{tool.run_dir}/top.mapped.v" if nonleaf else "/syn/closed.v"]


@pytest.mark.parametrize("settings", [{}, PYTHON])
@pytest.mark.parametrize("mode", ["top", "flat"])
def test_innovus_writes_the_wires_with_closed_and_the_constraints_with_open_blocks(tmp_path, monkeypatch, settings,
                                                                                   mode) -> None:
    driver = _driver(tmp_path, mode=mode, **settings)
    assert driver.load_par_tool()
    tool = driver.par_tool
    for step in ("write_netlist", "write_def", "write_gds"):
        monkeypatch.setattr(tool, step, lambda: True)
    os.makedirs(tool.run_dir, exist_ok=True)
    assert tool.write_design()
    words = ("unflatten_ilm", "flatten_ilm", "write_sdf", "extract_rc", "write_parasitics", "write_sdc")
    lines = [line.replace("tcl.eval('", "") for line in tool.output if not line.startswith("puts ")]
    order = [next((w for w in words if line.startswith(w)), None) for line in lines]
    wires = ["extract_rc", "write_parasitics", "write_parasitics"]
    expected = ["write_sdf", *wires, "write_sdc", "write_sdc"]
    if mode == "top":
        expected = ["flatten_ilm", "write_sdf", "unflatten_ilm", *wires, "flatten_ilm", "write_sdc", "write_sdc"]
    assert [word for word in order if word] == expected


@pytest.mark.parametrize("mode, blocks", [("top", ["/inner/inner.sim.v", "/block/block.sim.v"]), ("flat", [])])
def test_simulation_formal_and_power_get_the_netlists_of_all_blocks(tmp_path, mode, blocks) -> None:
    driver = _driver(tmp_path, mode=mode, **{"sim.inputs.level": "par", "formal.inputs.check": "lec",
                                             "power.inputs.level": "syn"})
    top = str(tmp_path / "top.v")
    assert driver.load_sim_tool() and driver.load_formal_tool() and driver.load_power_tool()
    for tool in (driver.sim_tool, driver.formal_tool, driver.power_tool):
        assert tool.input_files == [top, *blocks]


def test_power_before_synthesis_reads_only_the_sources(tmp_path) -> None:
    driver = _driver(tmp_path, **{"power.inputs.level": "rtl"})
    assert driver.load_power_tool()
    assert driver.power_tool.input_files == [str(tmp_path / "top.v")]


def test_a_block_with_several_parents_reaches_their_parent_once() -> None:
    old = dict(_ilm("inner"), gds="/old/inner.gds")
    syn_in = HammerDriver.par_output_to_syn_input({
        "vlsi.inputs.ilms": [old, _ilm("inner"), _ilm("other")],
        "par.outputs.output_ilms": [_ilm("left"), _ilm("right"), _ilm("other")]})
    assert syn_in is not None
    assert syn_in["vlsi.inputs.ilms"] == [_ilm(name) for name in ("inner", "other", "left", "right")]


@pytest.mark.parametrize("ilms, blocks", [
    (["inner", "block"], ["/inner/inner.sim.v", "/block/block.sim.v"]), ([], []), (None, [])])
def test_both_sides_of_the_formal_check_after_layout_have_the_blocks(ilms, blocks) -> None:
    par_out = {"par.inputs.input_files": ["/syn/closed.v"], "par.inputs.top_module": "top",
               "par.outputs.output_sim_netlist": "/par/top.sim.v"}
    if ilms is not None:
        par_out["vlsi.inputs.ilms"] = [_ilm(name) for name in ilms]
    formal_in = HammerDriver.par_output_to_formal_input(par_out)
    assert formal_in is not None
    assert formal_in["formal.inputs.reference_files"] == ["/syn/closed.v", *blocks]
    assert formal_in["formal.inputs.input_files"] == ["/par/top.sim.v"]
