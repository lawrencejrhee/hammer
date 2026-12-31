import gzip
import json
from pathlib import Path

import pytest

from hammer.common.cadence import CadenceTool
from hammer.vlsi import HammerDriver, HammerDriverOptions

CLOCK = 'create_clock -name "clk" -period 5.0 [get_ports clk]\n'
LOAD = "set_load 5 [all_outputs]\n"
WARNING = "Make sure that this SDC creates the clocks."


def _brings_its_clocks(tmp_path: Path, sdc: Path, stage: str = "par") -> bool:
    """Whether Innovus or Tempus reads the SDC first and without Hammer's clocks, instead of last and after them."""
    (tmp_path / "config.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.par_tool": "hammer.par.innovus",
        "vlsi.core.timing_tool": "hammer.timing.tempus",
        "vlsi.inputs.hierarchical.config_source": "none",
        "vlsi.inputs.clocks": [{"name": "clk", "period": "5 ns"}],
        "vlsi.technology.extra_macro_sizes": [],
        f"{stage}.inputs.input_files": ["top.v"],
        f"{stage}.inputs.top_module": "top",
        f"{stage}.inputs.post_synth_sdc": str(sdc),
    }))
    driver = HammerDriver(HammerDriverOptions(environment_configs=[], project_configs=[str(tmp_path / "config.json")],
                                              log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "obj")))
    run_dir = tmp_path / "rundir"
    run_dir.mkdir(exist_ok=True)
    assert getattr(driver, f"load_{stage}_tool")(run_dir=str(run_dir))
    tool = getattr(driver, f"{stage}_tool")
    assert isinstance(tool, CadenceTool)
    files = tool.generate_mmmc_script().split("-sdc_files [list ")[1].split("]")[0].split()
    clocks, pins = (str(run_dir / f"{kind}_constraints_fragment.sdc") for kind in ("clock", "pin"))
    assert files in ([str(sdc), pins], [clocks, pins, str(sdc)])
    return files[0] == str(sdc)


@pytest.mark.parametrize("text, clocks", [(CLOCK, True), (LOAD, False)], ids=["clocks", "no-clocks"])
class TestSDCThatCanBeRead:
    def test_plain(self, tmp_path, text, clocks) -> None:
        sdc = tmp_path / "my.sdc"
        sdc.write_text(text)
        assert _brings_its_clocks(tmp_path, sdc) is clocks

    @pytest.mark.parametrize("folder", ["rundir", "work"])
    def test_named_by_a_relative_path(self, tmp_path, monkeypatch, folder, text, clocks) -> None:
        for name in ("rundir", "work"):
            (tmp_path / name).mkdir()
        monkeypatch.chdir(tmp_path / "work")
        (tmp_path / folder / "my.sdc").write_text(text)
        assert _brings_its_clocks(tmp_path, Path("my.sdc")) is clocks

    @pytest.mark.parametrize("stage, name", [("par", "my.sdc.gz"), ("timing", "my.sdc.gz"), ("par", "my.sdc")])
    def test_zipped(self, tmp_path, stage, name, text, clocks) -> None:
        sdc = tmp_path / name
        sdc.write_bytes(gzip.compress(text.encode()))
        assert _brings_its_clocks(tmp_path, sdc, stage) is clocks

    def test_with_a_letter_that_is_not_utf8(self, tmp_path, text, clocks) -> None:
        sdc = tmp_path / "my.sdc"
        sdc.write_bytes(b"# caf\xe9\n" + text.encode())
        assert _brings_its_clocks(tmp_path, sdc) is clocks

    @pytest.mark.parametrize("line, folder", [
        ("source {tmp}/other/clocks.sdc", "other"),
        ('source "{tmp}/with space/clocks.sdc"', "with space"),
        ('source -echo "{tmp}/with space/clocks.sdc"', "with space"),
        ("source -echo -verbose clocks.sdc", "constraints"),
        ("read_sdc clocks.sdc", "rundir"),
        ("read_sdc -version 2.1 clocks.sdc", "rundir"),
        ("read_sdc clocks.sdc -echo", "rundir"),
        ("eval source clocks.sdc", "rundir"),
        ("if {{[info exists env(HOME)]}} {{ source clocks.sdc }}", "work"),
        ("source clocks", "work"),
    ])
    def test_that_sources_another_one(self, tmp_path, monkeypatch, capsys, line, folder, text, clocks) -> None:
        for name in ("constraints", "rundir", "work", folder):
            (tmp_path / name).mkdir(exist_ok=True)
        monkeypatch.chdir(tmp_path / "work")
        (tmp_path / folder / ("clocks.sdc" if ".sdc" in line else "clocks")).write_text(text)
        sdc = tmp_path / "constraints" / "my.sdc"
        sdc.write_text(line.format(tmp=tmp_path) + "\n")
        assert _brings_its_clocks(tmp_path, sdc) is clocks
        assert WARNING not in capsys.readouterr().out


@pytest.mark.parametrize("text", [
    "foreach {n p} {a 5 b 7} { create_clock -name $n -period $p [get_ports $n] }",
    "if {[info exists FAST]} { set P 2 } else { set P 5 }; create_clock -period $P [get_ports clk]",
    "create_generated_clock -name half -source [get_ports clk] -divide_by 2 [get_pins half/Q]",
    "eval create_clock -name clk -period 5 $options [get_ports clk]",
    "set clk [create_clock -name clk -period 5 [get_ports clk]]",
    "set name clk#1; create_clock -name $name -period 5 [get_ports clk]",
    'catch "create_clock -name clk -period 5 clk"',
])
def test_an_sdc_that_makes_clocks_in_another_way_replaces_hammers(tmp_path, capsys, text) -> None:
    sdc = tmp_path / "my.sdc"
    sdc.write_text(text + "\n")
    assert _brings_its_clocks(tmp_path, sdc)
    assert WARNING not in capsys.readouterr().out


def test_there_is_no_warning_when_one_of_the_files_makes_the_clocks(tmp_path, capsys) -> None:
    (tmp_path / "clocks.sdc").write_text(CLOCK)
    sdc = tmp_path / "my.sdc"
    sdc.write_text("source $env(UNITS)\nsource clocks.sdc\nsource missing.sdc\n")
    assert _brings_its_clocks(tmp_path, sdc)
    assert WARNING not in capsys.readouterr().out


@pytest.mark.parametrize("text", [
    "source missing.sdc",
    "source $env(CLOCKS)",
    "source [file join $folder clocks.sdc]",
    "source [clock_file]",
    "source \\\n  missing.sdc",
])
def test_an_sdc_that_sources_an_unknown_file_replaces_hammers_clocks_with_a_warning(tmp_path, capsys, text) -> None:
    sdc = tmp_path / "my.sdc"
    sdc.write_text(text + "\n")
    assert _brings_its_clocks(tmp_path, sdc)
    assert WARNING in capsys.readouterr().out


@pytest.mark.parametrize("name", ["missing.sdc", "cut.sdc.gz"])
def test_an_sdc_that_cannot_be_read_replaces_hammers_clocks_with_a_warning(tmp_path, capsys, name) -> None:
    (tmp_path / "cut.sdc.gz").write_bytes(gzip.compress(LOAD.encode())[:-10])
    assert _brings_its_clocks(tmp_path, tmp_path / name)
    assert WARNING in capsys.readouterr().out


@pytest.mark.parametrize("text", [
    "# if {$fast} { create_clock -period 2 [get_ports clk] }\n# source clocks.sdc",
    "set_load 5 [all_outputs] ;# no create_clock here; source clocks.sdc has them",
    "set_clock_latency -source 1 [get_clocks clk]",
    "set_input_delay 1 -clock clk [get_ports {source dest}]",
    "set_input_delay 1 -clock clk [get_ports {\n  source \n  dest\n}]",
    "set_input_delay 1 -clock clk [get_ports {source rundir}]",
    "set_false_path -to [get_ports [list \\\n  source \\\n  dest \\\n]]",
    "source my.sdc",
])
def test_an_sdc_without_clocks_keeps_hammers(tmp_path, monkeypatch, text) -> None:
    monkeypatch.chdir(tmp_path)
    sdc = tmp_path / "my.sdc"
    sdc.write_text(text + "\n")
    assert not _brings_its_clocks(tmp_path, sdc)
