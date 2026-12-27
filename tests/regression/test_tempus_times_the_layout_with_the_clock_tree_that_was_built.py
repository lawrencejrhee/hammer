import json
import os

import pytest

from hammer.vlsi import HammerDriver, HammerDriverOptions

CORNERS = [
    {"name": "ss", "type": "setup", "voltage": "1.6 V", "temp": "100 C"},
    {"name": "ff", "type": "hold", "voltage": "1.95 V", "temp": "-40 C"},
    {"name": "tt", "type": "extra", "voltage": "1.8 V", "temp": "25 C"},
]
VIEWS = ["ss.setup_view", "ff.hold_view", "tt.extra_view"]
PYTHON = {"par.innovus.version": "251", "par.innovus.use_python": True}


def _driver(tmp_path, **settings) -> HammerDriver:
    for name in ("top.mapped.v", "top.lvs.v"):
        (tmp_path / name).write_text("module top(input clk); endmodule\n")
    (tmp_path / "project.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.par_tool": "hammer.par.innovus",
        "vlsi.core.timing_tool": "hammer.timing.tempus",
        "vlsi.inputs.hierarchical.config_source": "none",
        "vlsi.inputs.mmmc_corners": CORNERS,
        "par.outputs.output_ilms": [],
        "par.inputs.top_module": "top",
        "par.inputs.input_files": [str(tmp_path / "top.mapped.v")],
        "timing.inputs.top_module": "top",
        "timing.inputs.input_files": [str(tmp_path / "top.lvs.v")],
        **settings,
    }))
    return HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(tmp_path / "project.json")],
        log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "obj")))


def _par_tool(tmp_path, monkeypatch, **settings):
    driver = _driver(tmp_path, **settings)
    assert driver.load_par_tool()
    tool = driver.par_tool
    for step in ("write_netlist", "write_def", "write_gds", "write_sdf"):
        monkeypatch.setattr(tool, step, lambda: True)
    os.makedirs(tool.run_dir, exist_ok=True)
    return tool


def _written(tool):
    assert tool.write_design()
    lines = [line.replace("tcl.eval('", "").replace("')", "") for line in tool.output]
    return [tuple(line.split()[2:]) for line in lines if line.startswith("write_sdc -view ")]


@pytest.mark.parametrize("settings", [{}, PYTHON])
@pytest.mark.parametrize("corners,views", [(CORNERS, VIEWS), ([], ["my_view"])])
def test_innovus_writes_the_constraints_of_every_view(tmp_path, monkeypatch, settings, corners, views) -> None:
    tool = _par_tool(tmp_path, monkeypatch, **{"vlsi.inputs.mmmc_corners": corners, **settings})
    assert _written(tool) == [(view, f"{tool.run_dir}/top.{view}.par.sdc") for view in views]
    mmmc = tool.generate_mmmc_script()
    assert all(f"create_analysis_view -name {view} " in mmmc for view in views)


def test_innovus_writes_no_constraints_for_the_top_of_a_hierarchical_design(tmp_path, monkeypatch) -> None:
    tool = _par_tool(tmp_path, monkeypatch, **{"vlsi.inputs.hierarchical.mode": "top"})
    assert _written(tool) == []


def test_innovus_names_the_constraints_only_when_it_wrote_them(tmp_path, monkeypatch) -> None:
    tool = _par_tool(tmp_path, monkeypatch)
    monkeypatch.setattr(type(tool).__mro__[1], "export_config_outputs", lambda self: {})
    tool.output_seq_cells = tool.output_all_regs = ""
    paths = [f"{tool.run_dir}/top.{view}.par.sdc" for view in VIEWS]
    for path in paths:
        assert tool.export_config_outputs()["par.outputs.post_par_sdcs"] is None
        with open(path, "w") as f:
            f.write("create_clock clk\n")
    assert tool.export_config_outputs()["par.outputs.post_par_sdcs"] == paths


@pytest.mark.parametrize("sdcs", [None, ["/par/a.sdc", "/par/b.sdc"]])
def test_timing_gets_the_constraints_that_place_and_route_names(sdcs) -> None:
    par_out = {"par.outputs.output_netlist": "/par/top.lvs.v", "par.inputs.top_module": "top",
               "par.inputs.post_synth_sdc": None, "par.outputs.spefs": []}
    if sdcs is not None:
        par_out["par.outputs.post_par_sdcs"] = sdcs
    timing_in = HammerDriver.par_output_to_timing_input(par_out)
    assert timing_in is not None and timing_in["timing.inputs.post_par_sdcs"] == sdcs


def _tempus_script(tmp_path, **settings):
    driver = _driver(tmp_path, **settings)
    assert driver.load_timing_tool()
    tool = driver.timing_tool
    os.makedirs(tool.run_dir, exist_ok=True)
    assert tool.init_design()
    return "\n".join(tool.output)


def _constraints_after_layout(tmp_path):
    """The constraints that Innovus writes, one file for each view; their paths relative to the project."""
    paths = []
    for latency, view in enumerate(VIEWS):
        (tmp_path / f"{view}.sdc").write_text(
            "create_clock [get_ports clk]  -name clk -period 2.000000\n"
            "set_propagated_clock  [get_clocks {clk}]\n"
            f"set_clock_latency -source -early -max -rise  -0.{latency} \\\n"
            "    [get_ports {clk}] -clock clk \n"
            "set_clock_uncertainty 0.1 [get_clocks {clk}]\nset_input_delay -clock clk 0.4 [get_ports {a}]\n")
        paths.append(f"{view}.sdc")
    return paths


def _commands(path):
    return [line.split() for line in path.read_text().splitlines() if line and not line.startswith("#")]


@pytest.mark.parametrize("mode", ["flat", "leaf"])
def test_tempus_times_every_view_with_its_own_clock_tree_and_the_constraints_of_the_stage(tmp_path, monkeypatch,
                                                                                          mode) -> None:
    monkeypatch.chdir(tmp_path)
    script = _tempus_script(tmp_path, **{"timing.inputs.post_par_sdcs": _constraints_after_layout(tmp_path),
                                         "vlsi.inputs.hierarchical.mode": mode})
    run_dir = tmp_path / "obj" / "timing-rundir"
    tree = ("update_constraint_mode -name my_constraint_mode "
            f"-sdc_files [concat [get_db constraint_mode:my_constraint_mode .sdc_files] {run_dir}/clock_tree.sdc]\n")
    assert script.index("read_mmmc") < script.index(tree) < script.index("init_design")
    assert _commands(run_dir / "clock_tree.sdc") == [["set_propagated_clock", "[get_clocks", "{clk}]"]]
    for latency, view in enumerate(VIEWS):
        own = f"update_analysis_view -name {view} -latency_file {run_dir}/{view}.clock_latency.sdc\n"
        assert script.index("read_mmmc") < script.index(own) < script.index("init_design")
        assert _commands(run_dir / f"{view}.clock_latency.sdc") == [
            f"set_clock_latency -source -early -max -rise -0.{latency} [get_ports {{clk}}] -clock clk".split()]


def test_every_view_keeps_the_constraint_mode_that_hooks_name(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    script = _tempus_script(tmp_path, **{"timing.inputs.post_par_sdcs": _constraints_after_layout(tmp_path)})
    assert "create_constraint_mode" not in script
    assert not [line for line in script.splitlines() if "update_analysis_view" in line and "-constraint_mode" in line]


def test_tempus_keeps_the_common_constraints_for_the_top_of_a_hierarchical_design(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    script = _tempus_script(tmp_path, **{"timing.inputs.post_par_sdcs": _constraints_after_layout(tmp_path),
                                         "vlsi.inputs.hierarchical.mode": "top"})
    assert "update_analysis_view" not in script


def test_tempus_keeps_the_common_constraints_without_such_files(tmp_path) -> None:
    assert "update_analysis_view" not in _tempus_script(tmp_path)


def test_tempus_reports_setup_and_hold(tmp_path) -> None:
    driver = _driver(tmp_path)
    assert driver.load_timing_tool()
    tool = driver.timing_tool
    assert tool.run_sta()
    reports = {line.split(" > ")[1]: line.split() for line in tool.output if line.startswith("report_timing ")}
    assert "-early" not in reports["timing.rpt"] and "-early" in reports["hold.rpt"]
