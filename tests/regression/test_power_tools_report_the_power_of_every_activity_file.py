import json
import os

import pytest

from hammer.common.cadence import CadenceTool
from hammer.vlsi import HammerDriver, HammerDriverOptions

CORNERS = [{"name": "ss", "type": "setup", "voltage": "1.6 V", "temp": "100 C"},
           {"name": "tt", "type": "extra", "voltage": "1.8 V", "temp": "25 C"}]


def _power_tool(tmp_path, name, **settings):
    (tmp_path / "top.v").write_text("module top(input clk); endmodule\n")
    (tmp_path / "project.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.power_tool": f"hammer.power.{name}",
        "vlsi.inputs.hierarchical.config_source": "none",
        "vlsi.inputs.power_spec_mode": "empty",
        "vlsi.inputs.mmmc_corners": CORNERS,
        "power.inputs.level": "par",
        "power.inputs.database": "",
        "power.inputs.top_module": "top",
        "power.inputs.input_files": [str(tmp_path / "top.v")],
        "power.inputs.tb_name": "bench",
        "power.inputs.tb_dut": "chip.dut",
        **settings,
    }))
    driver = HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(tmp_path / "project.json")],
        log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "obj")))
    assert driver.load_power_tool()
    os.makedirs(driver.power_tool.run_dir, exist_ok=True)
    return driver.power_tool


def _commands(tool):
    return [line for line in "\n".join(tool.output).splitlines() if not line.startswith("puts ")]


def test_joules_reads_every_activity_file_before_it_reports_its_power(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    saifs = ["sim-rundir/add/ucli.saif", "/runs/sub-1/ucli.saif", f"{tmp_path}/sim-rundir/add/ucli.saif"]
    tool = _power_tool(tmp_path, "joules", **{"power.inputs.saifs": saifs})
    assert tool.report_power()
    expected = []
    for path, name, stim in ((f"{tmp_path}/sim-rundir/add/ucli.saif", "add.ucli.saif", "add_ucli_saif"),
                             ("/runs/sub-1/ucli.saif", "sub-1.ucli.saif", "sub_1_ucli_saif")):
        expected += [f"read_stimulus -file {path} -dut_instance bench/chip/dut -alias {stim} -append",
                     f"compute_power -mode average -stim {stim} -append",
                     f"report_power -stims {stim} -indent_inst -unit mW -out {name}.report"]
    assert [line for line in _commands(tool) if "ucli" in line] == expected


def test_files_with_the_same_name_get_names_of_their_own(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    different = {"runs/a.vcd": "a.vcd", "b.vcd": "b.vcd"}
    assert CadenceTool.report_names(list(different), 1) == different
    assert CadenceTool.report_names(list(different), 2) == {"runs/a.vcd": "runs.a.vcd", "b.vcd": "b.vcd"}
    paths = ["/idle/sim/ucli.saif", "/busy//sim/ucli.saif", "/busy/ucli.saif", "/ucli.saif", "ucli.saif"]
    names = CadenceTool.report_names(paths, 1)
    assert list(names) == paths and list(names.values()) == [
        "idle.sim.ucli.saif", "busy.sim.ucli.saif", "busy.ucli.saif", ".ucli.saif", f"{tmp_path.name}.ucli.saif"]
    same = CadenceTool.report_names(["out.vcd", str(tmp_path / "out.vcd")], 1)
    assert list(same.values()) == ["out.vcd", "out.vcd"]


def test_joules_reads_and_reports_waveforms_with_the_same_name(tmp_path) -> None:
    waveforms = ["/runs/add/out.fsdb", "/runs/sub/out.fsdb", "/runs/sub/own.fsdb"]
    tool = _power_tool(tmp_path, "joules", **{"power.inputs.waveforms": waveforms, "power.inputs.report_configs": [
        {"waveform_path": waveforms[1], "report_stem": "second", "module": "top"},
        {"waveform_path": "/runs/add/own.fsdb", "report_stem": "third", "module": "top"}]})
    assert tool.report_power()
    lines = _commands(tool)
    reads = [line.split() for line in lines if line.startswith("read_stimulus ")]
    assert [words[2] for words in reads] == [*waveforms, "/runs/add/own.fsdb"]
    assert len({words[-2] for words in reads}) == 4
    reports = [line.split() for line in lines if line.startswith("report_power ") and "-by_hierarchy" not in line]
    folder = f"{tool.run_dir}/reports/"
    aliases = [words[-2] for words in reads]
    assert [(words[2], words[-1]) for words in reports] == [
        (aliases[0], folder + "add.out.power.rpt"), (aliases[1], folder + "sub.out.power.rpt"),
        (aliases[2], folder + "own.power.rpt"), (aliases[1], folder + "second.power.rpt"),
        (aliases[3], folder + "third.power.rpt")]


def _voltus_folders(tmp_path, monkeypatch, **settings):
    """The folders that the reports are written to and those that the rail analysis reads."""
    tool = _power_tool(tmp_path, "voltus", **settings)
    analyses = []
    monkeypatch.setattr(tool, "rail_analysis",
                        lambda method, power_dir, output_dir=None: analyses.append((power_dir, output_dir)) or True)
    assert tool.active_power() and tool.active_rail()
    written = [line.split("-out_dir ")[1] for line in _commands(tool) if line.startswith("report_power ")]
    return written, analyses


@pytest.mark.parametrize("corners, folder, views", [
    (CORNERS, "activePowerReports.", [".ss.setup_view", ".tt.extra_view"]), ([], "activePower.", [""])])
def test_the_rail_analysis_of_voltus_reads_what_the_power_analysis_wrote(tmp_path, monkeypatch, corners, folder,
                                                                         views) -> None:
    written, analyses = _voltus_folders(tmp_path, monkeypatch, **{
        "vlsi.inputs.mmmc_corners": corners,
        "power.inputs.waveforms": ["/runs/a.vcd", "/runs/b.fsdb", "/other/b.fsdb"],
        "power.inputs.start_times": ["0ns", "1ns", "2ns"],
        "power.inputs.end_times": ["5ns", "6ns", "7ns"],
        "power.inputs.saifs": ["/runs/add/ucli.saif", "/idle/sim/ucli.saif", "/busy/sim/ucli.saif"],
    })
    names = ["a.vcd", "runs.b.fsdb", "other.b.fsdb", "add.ucli.saif", "idle.sim.ucli.saif", "busy.sim.ucli.saif"]
    assert analyses == [("activePowerReports", "activeRailReports")] + [
        (folder + name, "activeRailReports." + name) for name in names]
    assert written == [power_dir + view for power_dir, _ in analyses for view in views]


def test_voltus_looks_for_the_design_in_a_nested_test_bench(tmp_path) -> None:
    tool = _power_tool(tmp_path, "voltus", **{"power.inputs.waveforms": ["/runs/a.vcd"],
                                              "power.inputs.start_times": ["0ns"], "power.inputs.end_times": ["5ns"],
                                              "power.inputs.saifs": ["/runs/add/ucli.saif"]})
    assert tool.active_power()
    scopes = [line.split("-scope ")[1] for line in _commands(tool) if line.startswith("read_activity_file ")]
    assert scopes == ["bench/chip/dut"] * 2


def test_voltus_says_which_waveforms_have_no_time_window(tmp_path, monkeypatch, capfd) -> None:
    written, analyses = _voltus_folders(tmp_path, monkeypatch, **{
        "vlsi.inputs.mmmc_corners": [],
        "power.inputs.waveforms": ["/runs/a.vcd", "/runs/b.vcd"],
        "power.inputs.start_times": ["0ns"],
        "power.inputs.end_times": ["5ns"],
    })
    assert written == ["activePowerReports", "activePower.a.vcd"] == [power_dir for power_dir, _ in analyses]
    log = capfd.readouterr().out
    assert "need a time for every waveform" in log and "['/runs/b.vcd']" in log
