import json
import os
import re
from pathlib import Path

import pytest

from hammer.vlsi import HammerDriver, HammerDriverOptions

CORNERS = [{"name": "ss", "type": "setup", "voltage": "1.6 V", "temp": "100 C"},
           {"name": "ff", "type": "hold", "voltage": "1.95 V", "temp": "-40 C"},
           {"name": "tt", "type": "extra", "voltage": "1.8 V", "temp": "25 C"}]
VIEWS = [".ss.setup_view", ".ff.hold_view", ".tt.extra_view"]
SAIFS = ["/runs/add/ucli.saif", "/runs/sub/ucli.saif"]
NAMES = ["add.ucli.saif", "sub.ucli.saif"]
TODAY = ["static", "vectorless", "activity", "rail"]


def _voltus(tmp_path, analyses=None, saifs=SAIFS, corners=CORNERS, **settings):
    (tmp_path / "top.v").write_text("module top(input clk); endmodule\n")
    (tmp_path / "project.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.power_tool": "hammer.power.voltus",
        "vlsi.inputs.hierarchical.config_source": "none",
        "vlsi.inputs.power_spec_mode": "empty",
        "vlsi.inputs.mmmc_corners": corners,
        "power.inputs.level": "par",
        "power.inputs.database": "",
        "power.inputs.top_module": "top",
        "power.inputs.input_files": [str(tmp_path / "top.v")],
        "power.inputs.tb_name": "bench",
        "power.inputs.tb_dut": "chip.dut",
        "power.inputs.waveforms": ["/runs/a.vcd"],
        "power.inputs.start_times": ["0ns"],
        "power.inputs.end_times": ["5ns"],
        "power.inputs.saifs": saifs,
        **({} if analyses is None else {"power.voltus.analyses": analyses}),
        **settings,
    }))
    driver = HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(tmp_path / "project.json")],
        log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "obj")))
    assert driver.load_power_tool()
    os.makedirs(driver.power_tool.run_dir, exist_ok=True)
    return driver.power_tool


def _analyze(tool, monkeypatch):
    """The reports that the script writes and the power results that the rail analysis reads."""
    rails = []
    monkeypatch.setattr(tool, "rail_analysis",
                        lambda method, power_dir, output_dir=None: rails.append(power_dir) or True)
    for name in ("static_power", "active_power", "average_power", "static_rail", "active_rail"):
        assert getattr(tool, name)()
    lines = [line for line in "\n".join(tool.output).splitlines() if not line.startswith("puts ")]
    return lines, [line.split("-out_dir ")[1] for line in lines if line.startswith("report_power ")], rails


def _folders(kind):
    return {"static": ["staticPowerReports"], "vectorless": ["activePowerReports"],
            "activity": [f"activePowerReports.{name}" for name in ["a.vcd", *NAMES]],
            "average": [f"averagePowerReports.{name}" for name in NAMES]}[kind]


@pytest.mark.parametrize("analyses", [
    None, TODAY, ["static"], ["vectorless"], ["activity"], ["average"], ["static", "rail"], ["vectorless", "rail"],
    ["activity", "rail"], ["average", "static", "rail"], ["rail", "average", "activity", "vectorless", "static"], []])
def test_each_analysis_writes_its_reports_only_when_it_is_asked_for(tmp_path, monkeypatch, analyses) -> None:
    tool = _voltus(tmp_path, analyses)
    assert tool.check_level()
    _, written, rails = _analyze(tool, monkeypatch)
    asked = TODAY if analyses is None else analyses
    power = [kind for kind in ("static", "vectorless", "activity", "average") if kind in asked]
    assert written == [folder + view for kind in power for folder in _folders(kind) for view in VIEWS]
    assert rails == [folder for kind in power if kind != "average" and "rail" in asked for folder in _folders(kind)]


@pytest.mark.parametrize("only_extra, views", [(False, VIEWS), (True, VIEWS[2:])])
def test_the_average_power_comes_from_the_toggle_counts_of_each_file(tmp_path, monkeypatch, only_extra, views) -> None:
    tool = _voltus(tmp_path, ["average"], **{"power.inputs.extra_corners_only": only_extra})
    lines, _, _ = _analyze(tool, monkeypatch)
    expected = []
    for path, name in zip(SAIFS, NAMES):
        expected += [f"read_activity_file -reset -format SAIF {path} -scope bench/chip/dut"]
        expected += [f"report_power -view {view[1:]} -out_dir averagePowerReports.{name}{view}" for view in views]
    at = lines.index(expected[0])
    assert lines[at:] == expected
    assert [line for line in lines[:at] if "power_method" in line][-1] == "set_db power_method static"


def test_the_average_power_needs_no_corners(tmp_path, monkeypatch) -> None:
    _, written, _ = _analyze(_voltus(tmp_path, ["average"], corners=[]), monkeypatch)
    assert written == [f"averagePowerReports.{name}" for name in NAMES]


def test_the_steps_that_hooks_can_name_stay_the_same(tmp_path) -> None:
    names = {tuple(step.name for step in _voltus(tmp_path, analyses).steps) for analyses in (None, ["average"], [])}
    assert len(names) == 1 and {"static_power", "active_power", "static_rail", "active_rail"} <= set(names.pop())


@pytest.mark.parametrize("analyses, saifs, says", [
    (["average"], [], "asks for the average power of the SAIF files, but there are none"),
    (["static", "averages", "dynamic"], SAIFS, "is ['static', 'averages', 'dynamic']. Give a list with any of ['stat"),
    ("average", SAIFS, "is 'average'. Give a list with any of"),
    (["rail"], SAIFS, "asks for rail, which needs static, vectorless or activity in the list too."),
    (["average", "rail"], SAIFS, "asks for rail, which needs static, vectorless or activity in the list too."),
    (["activity"], [], "asks only for activity, but there is no SAIF file and no waveform with a start and an end"),
    (["rail", "activity"], [], "asks only for activity, but there is no SAIF file and no waveform")])
def test_a_choice_that_cannot_work_stops_before_voltus_starts(tmp_path, capfd, analyses, saifs, says) -> None:
    tool = _voltus(tmp_path, analyses, saifs, **{"power.inputs.start_times": []})
    assert not tool.check_level()
    assert f"power.voltus.analyses {says}" in capfd.readouterr().out


@pytest.mark.parametrize("analyses", [None, ["static", "activity"], ["vectorless", "activity", "rail"]])
def test_other_analyses_do_not_need_an_activity_file(tmp_path, analyses) -> None:
    assert _voltus(tmp_path, analyses, [], **{"power.inputs.start_times": []}).check_level()


def test_reports_of_an_earlier_run_are_named(tmp_path, monkeypatch, capfd) -> None:
    tool = _voltus(tmp_path, ["average"])
    run_dir = Path(tool.run_dir)
    folders = ["averagePowerReports.add", "activePowerReports.of_a_hook",
               "activePowerReports", "averagePowerReports.mul", "staticRailReports/VDD", "fv"]
    for folder in folders:
        (run_dir / folder).mkdir(parents=True)
        (run_dir / folder / "power.rpt").touch()
        for path in (run_dir / folder / "power.rpt", run_dir / folder, (run_dir / folder).parent):
            os.utime(path, (1, 1))

    def writes(*written):
        def run(args, cwd):
            for folder in written:
                (run_dir / folder / "power.rpt").write_text("new")
            return ""
        monkeypatch.setattr(tool, "run_executable", run)

    monkeypatch.setattr(tool, "check_script_end", lambda *args: True)
    writes(*folders[:2])
    assert tool.average_power() and tool.run_voltus()
    named = re.findall(r"are from an earlier run: ([\w., ]+)", capfd.readouterr().out)
    assert named == ["activePowerReports, averagePowerReports.mul, staticRailReports"]
    writes(*folders)
    assert tool.run_voltus() and "from an earlier run" not in capfd.readouterr().out


def test_power_grid_libraries_are_made_for_the_rail_analysis_only(tmp_path, monkeypatch) -> None:
    tool = _voltus(tmp_path, ["static", "vectorless", "activity", "average"])
    monkeypatch.setattr(tool, "run_executable", lambda *args, **kwargs: pytest.fail("a program started"))
    before = sorted(os.listdir(tool.run_dir))
    assert tool.init_technology() and sorted(os.listdir(tool.run_dir)) == before
