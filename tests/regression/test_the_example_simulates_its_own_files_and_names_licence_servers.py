import json
import re
from pathlib import Path

import pytest

from hammer.config import combine_configs, load_config_from_string

REPO = Path(__file__).resolve().parents[2]
E2E = REPO / "e2e"


@pytest.mark.parametrize("design", ["gcd", "pass"])
@pytest.mark.parametrize("level", ["rtl", "syn", "par"])
def test_a_simulation_has_the_level_the_files_and_the_timing_of_its_name(design, level) -> None:
    config = combine_configs([{"sim.inputs.input_files": ["netlist.v"]}, load_config_from_string(
        (E2E / f"configs-design/{design}/sim-{level}.yml").read_text(), is_yaml=True)])
    bench = f"src/{design}_tb.v"
    assert (E2E / bench).is_file()
    assert config["sim.inputs.level"] == level
    assert config["sim.inputs.input_files"] == [f"src/{design}.v" if level == "rtl" else "netlist.v", bench]
    assert config.get("sim.inputs.timing_annotated", False) is (level != "rtl")
    assert "sim.inputs.options" not in config


SRAM_DEFINES = ["SRAM_NAME=sram22_64x32m4w8", "DATA_WIDTH=32", "ADDR_WIDTH=6", "WMASK_WIDTH=4"]


@pytest.mark.parametrize("design, defines", [
    ("gcd", ["CLOCK_PERIOD=10"]), ("pass", ["CLOCK_PERIOD=10"]),
    ("sram_wrapper_sky130", [*SRAM_DEFINES, "CLOCK_PERIOD=10"])])
@pytest.mark.parametrize("level", ["syn", "par"])
def test_a_gate_level_simulation_uses_the_cell_models_that_have_delays(design, defines, level) -> None:
    folder = E2E / "configs-design" / design
    paths = (REPO / "hammer/technology/sky130/defaults.yml", E2E / "configs-pdk/sky130.yml",
             *(folder / name for name in ("common.yml", "sky130.yml", f"sim-{level}.yml")))
    config = combine_configs([{f"{action}.inputs.{key}": [] for key in ("defines", "options", "input_files")
                               for action in ("synthesis", "sim", "power")},
                              *(load_config_from_string(p.read_text(), True, str(p.parent)) for p in paths)])
    assert config["sim.inputs.defines"] == defines
    assert config["sim.inputs.level"] == level and config["sim.inputs.timing_annotated"] is True
    assert config["sim.inputs.input_files"] == [f"src/{config['sim.inputs.tb_name']}.v"]


def test_no_example_asks_for_power_pins_that_its_netlists_lack() -> None:
    config = load_config_from_string((E2E / "configs-pdk/sky130.yml").read_text(), is_yaml=True)
    assert "USE_POWER_PINS" not in config["sim.inputs.defines"]


def test_the_sram_example_connects_every_pin_of_its_macro() -> None:
    srams = json.loads((REPO / "hammer/technology/sky130/sram-cache.json").read_text())
    sram = next(s for s in srams if s["name"] == "sram22_64x32m4w8")
    pins = {name for port in sram["ports"] for key, name in port.items() if key.endswith("port name")}
    pins |= {port["name"] for port in sram["extra ports"]}
    wrapper = (E2E / "src/sram_wrapper_sky130.v").read_text()
    assert set(re.findall(r"\.(\w+)\(", wrapper)) == pins


@pytest.mark.parametrize("design", ["gcd", "pass"])
@pytest.mark.parametrize("level", ["rtl", "syn", "par"])
def test_every_power_stage_has_its_settings(design, level) -> None:
    settings = E2E / f"configs-design/{design}/power-{level}-sky130.yml"
    config = load_config_from_string(settings.read_text(), is_yaml=True)
    assert config["power.inputs.level"] == level
    assert config["vlsi.core.power_tool"] == "hammer.power." + ("voltus" if level == "par" else "joules")
    if level == "par":
        assert config["power.inputs.database"] == f"build-sky130-cm/{design}/par-rundir/{design}_FINAL"


@pytest.mark.parametrize("env", ["a", "bwrc", "inst"])
def test_a_licence_value_is_a_list_of_servers(env) -> None:
    config = load_config_from_string((E2E / f"configs-env/{env}-env.yml").read_text(), is_yaml=True)
    licences = {key: value.split(":") for key, value in config.items() if key.endswith(("_LICENSE_FILE", "_LIC_FILE"))}
    assert len(licences) == 4
    for key, servers in licences.items():
        assert [s for s in servers if not re.fullmatch(r"\d+@[\w.-]+", s)] == [], key
