import json
import sys
from pathlib import Path

import pytest

from hammer.lvs.nop import NopLVS
from hammer.technology.sky130 import setup_calibre_lvs_deck
from tests.utils import sky130_open_pdk, sky130_scl_project as scl

# The settings that such a plugin has from the sky130 plugin of ucb-bar/hammer, which its defaults.yml was copied from.
DEFAULTS = """
technology.sky130:
  sky130A: "/path/to/sky130A"
  sky130_nda: "/path/to/skywater-src-nda"
  sky130_cds: "/path/to/sky130_cds"
  sram22_sky130_macros: "/path/to/sram22_sky130_macros"
  openram_lib: "/path/to/sky130_sram_macros"
  pdk_home: "${technology.sky130.sky130_nda}/s8/V2.0.1"
  pdk_home_meta: lazysubst
  lvs_deck_sources: []
  drc_blackbox_srams: false
  lvs_blackbox_srams: false
  io_file: "extra/my_ring.io"
technology.core.stackup: "mine"
technology.core.tap_cell_rail_reference: "my_rail_*"
vlsi.technology.placement_site: "mysite"
"""
CONFIG = {
    "name": "mine", "grid_unit": "0.001",
    "installs": [{"id": "$SKY130A", "path": "technology.sky130.sky130A"}],
    "libraries": [{"name": "my_cells", "spice_file": "cache/sky130_fd_sc_hd.cdl", "verilog_sim": "cache/primitives.v",
                   "nldm_liberty_file": "$SKY130A/libs.ref/sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib",
                   "lef_file": "cache/sky130_fd_sc_hd__nom.tlef", "provides": [{"lib_type": "stdcell"}]}],
    "drc_decks": [{"tool_name": "pegasus", "deck_name": "mine", "path": "/decks/my.drc.pvl"}],
    "lvs_decks": [{"tool_name": "pegasus", "deck_name": "mine", "path": "/decks/my.lvs.pvl"}],
    "special_cells": [{"cell_type": "endcap", "name": ["my_endcap"]}],
}
EXTENDS = "from hammer.technology.sky130 import SKY130Tech\n\n\nclass MyTech(SKY130Tech):\n    {}\n\n\ntech = MyTech()\n"


@pytest.fixture
def load(tmp_path, monkeypatch):
    """Load the technology my_sky130 with this class body, .tech.json and settings."""
    work = scl.project(tmp_path)
    scl.isolate(monkeypatch, work)
    pdk = sky130_open_pdk.add_open_libraries(tmp_path / "pdk")
    monkeypatch.syspath_prepend(str(tmp_path / "plugins"))

    def run(body="pass", config=CONFIG, defaults=DEFAULTS, suffix="json", **settings):
        package = tmp_path / "plugins" / "my_sky130"
        sys.modules.pop("my_sky130", None)
        scl.write(package / "__init__.py", EXTENDS.format(body))
        scl.write(package / "defaults.yml", defaults)
        if config is not None:
            scl.write(package / f"my_sky130.tech.{suffix}", json.dumps(config))
        design = json.loads((work / "design.yml").read_text())
        keep = {key: value for key, value in design.items()
                if not key.startswith("technology.sky130.") and key != "vlsi.technology.placement_site"}
        scl.write(work / "design.yml", json.dumps(keep))
        return sky130_open_pdk.load(work, {
            "vlsi.core.technology": "my_sky130", "technology.sky130.sky130A": str(pdk), **settings})
    yield run
    sys.modules.pop("my_sky130", None)


@pytest.mark.parametrize("suffix", ["json", "yml"])
def test_the_libraries_and_decks_of_its_tech_json_are_used(load, tmp_path, suffix) -> None:
    driver = load(suffix=suffix)
    tech, cache = driver.tech, tmp_path / "project" / "build" / "tech-my_sky130-cache"
    assert [library.name for library in tech.config.libraries] == ["my_cells"]
    assert [deck.path for deck in tech.get_drc_decks_for_tool("pegasus") + tech.get_lvs_decks_for_tool("pegasus")] == \
        ["/decks/my.drc.pvl", "/decks/my.lvs.pvl"]
    # The files that a .tech.json names in cache/ are still made from the PDK.
    for name in ("sky130_fd_sc_hd.cdl", "sky130_fd_sc_hd.v", "primitives.v", "sky130_fd_sc_hd__nom.tlef",
                 "sky130_ef_io.lef"):
        assert (cache / name).is_file(), name


@pytest.mark.parametrize("macros", [False, True])
def test_every_stage_gets_the_hooks_of_sky130(load, tmp_path, macros) -> None:
    folder = tmp_path / "macros"
    if macros:
        folder.mkdir()
    tech = load(**{"technology.sky130.sram22_sky130_macros": str(folder)}).tech
    names = {tool: [hook.step.name for hook in hooks if hook.step is not None] for tool, hooks in {
        "genus": tech.get_tech_syn_hooks("genus"), "innovus": tech.get_tech_par_hooks("innovus"),
        "joules": tech.get_tech_power_hooks("joules"), "drc": tech.get_tech_drc_hooks("pegasus"),
        "lvs": tech.get_tech_lvs_hooks("pegasus"), "calibre": tech.get_tech_lvs_hooks("calibre")}.items()}
    assert names["genus"] == names["joules"] == []
    assert names["innovus"] == ["sky130_innovus_settings", "sky130_connect_nets", "sky130_connect_nets2",
                                "sky130_add_endcaps"]
    assert "pegasus_check_deck" in names["drc"] and "pegasus_lvs_short_tie_cell_resistors" in names["lvs"]
    assert ("sram22_lvs_recognize_gates_all" in names["calibre"]) is macros


def test_its_own_settings_win_and_only_missing_sky130_settings_are_added(load) -> None:
    driver = load()
    get = driver.database.get_setting
    assert get("technology.sky130.io_file") == "extra/my_ring.io"
    assert get("vlsi.technology.placement_site") == "mysite"
    assert get("technology.core.stackup") == "mine"
    assert get("technology.sky130.stdcell_library") == "sky130_fd_sc_hd"
    assert get("drc.pegasus.exclude_io_cells") is False
    # sky130 has this one for its own files, so it does not count for the plugin.
    assert get("par.inputs.gds_map_file") is None


def test_a_gen_config_of_its_own_still_counts_beside_a_tech_json(load) -> None:
    driver = load("def gen_config(self):\n        self.config.libraries[0].name = 'changed'")
    assert [library.name for library in driver.tech.config.libraries] == ["changed"]


def test_its_own_files_are_not_replaced_by_cached_ones_of_the_same_name(load, tmp_path) -> None:
    own = str(scl.write(tmp_path / "own" / "sky130_fd_sc_hd.cdl", "* my cells\n"))
    config = {**CONFIG, "libraries": [{**CONFIG["libraries"][0], "spice_file": own}]}
    cached = str(tmp_path / "project" / "build" / "tech-my_sky130-cache" / "sky130_fd_sc_hd.cdl")
    assert load(config=config).tech.config.libraries[0].spice_file == own
    assert load("override_with_cached_files = True", config).tech.config.libraries[0].spice_file == cached


def test_netgen_gets_the_cached_netlist_that_the_tech_json_names(load, tmp_path) -> None:
    cells = tmp_path / "pdk" / "sky130A" / "libs.ref" / "sky130_fd_sc_hd" / "cdl" / "sky130_fd_sc_hd.cdl"
    cells.write_text("M1 a nfet_01v8 w\nM2 a special_nfet_01v8 w\nM3 a pfet_01v8_hvt w\nM4 a sky130_fd_pr__nfet_01v8 w\n")
    path = load(**{"vlsi.core.lvs_tool": "hammer.lvs.netgen"}).tech.cache_dir + "/sky130_fd_sc_hd.cdl"
    with open(path) as netlist:
        assert [line.split()[2] for line in netlist if line.startswith("M")] == [
            "sky130_fd_pr__nfet_01v8", "sky130_fd_pr__special_nfet_01v8", "sky130_fd_pr__pfet_01v8_hvt",
            "sky130_fd_pr__nfet_01v8"]


def test_a_null_in_its_defaults_stays_null(load) -> None:
    defaults = DEFAULTS.replace('"${technology.sky130.sky130_nda}/s8/V2.0.1"', "null").replace(
        "  pdk_home_meta: lazysubst\n", "").replace("lvs_deck_sources: []", "lvs_deck_sources: null").replace(
        '"/path/to/skywater-src-nda"', "null")
    get = load(defaults=defaults).database.get_setting
    assert [get(f"technology.sky130.{key}") for key in ("pdk_home", "lvs_deck_sources", "sky130_nda")] == [None] * 3


def test_a_file_among_the_settings_of_sky130_is_found(load) -> None:
    get = load(defaults=DEFAULTS.replace('  io_file: "extra/my_ring.io"\n', "")).database.get_setting
    assert Path(get("technology.sky130.io_file")).is_file()


@pytest.mark.parametrize("merged", [False, True])
def test_lvs_gets_the_netlists_of_the_srams(load, tmp_path, merged) -> None:
    folder, name = tmp_path / "macros", "sram22_64x32m4w8"
    for file in [f"{name}/{name}{suffix}" for suffix in (".lef", ".gds", ".v", ".spice", "_tt_025C_1v80.lib")] + \
            ["sram22.spice"] * merged:
        scl.write(folder / file, "text\n")
    driver = load(**{"technology.sky130.sram22_sky130_macros": str(folder), "vlsi.inputs.sram_parameters": [
        {"name": name, "family": "1rw", "depth": "64", "width": 32, "mask": "true", "vt": "svt", "mux": 4}],
        "vlsi.core.sram_generator_tool": "hammer.technology.sky130.sram_compiler",
        "vlsi.inputs.mmmc_corners": [{"name": "tt", "type": "extra", "voltage": "1.80 V", "temp": "25 C"}]})
    assert driver.load_sram_generator_tool()
    success, output = driver.run_sram_generator()
    assert success
    netlist = folder / "sram22.spice" if merged else folder / name / f"{name}.spice"
    assert {extra["library"]["spice_file"] for extra in output["vlsi.technology.extra_libraries"]} == {str(netlist)}


def test_every_calibre_lvs_deck_of_its_tech_json_is_written(load, tmp_path) -> None:
    config = {**CONFIG, "lvs_decks": CONFIG["lvs_decks"] + [
        {"tool_name": "calibre", "deck_name": name, "path": f"cache/{name}"} for name in ("rules", "made_by_plugin")]}
    source = str(scl.write(tmp_path / "decks" / "source", "SOURCE PATH x\nLVS BOX a\n"))
    tech = load(config=config, **{"technology.sky130.lvs_deck_sources": ["unused", source]}).tech
    made = scl.write(Path(tech.cache_dir) / "made_by_plugin", "// mine\n")
    tool = NopLVS()
    tool.name, tool.technology, tool.logger = "calibre", tech, tech.logger
    tool.set_database(tech._database)
    assert setup_calibre_lvs_deck(tool)
    text = (Path(tech.cache_dir) / "rules").read_text()
    assert "LVS BOX a\n" in text and "SOURCE PATH" not in text
    assert made.read_text() == "// mine\n"
    made.unlink()
    assert not setup_calibre_lvs_deck(tool)


def test_without_a_tech_json_it_has_the_libraries_of_sky130(load) -> None:
    driver = load(config=None)
    text = " ".join(library.model_dump_json() for library in driver.tech.config.libraries)
    assert "sky130_fd_sc_hd__tt_025C_1v80.lib" in text and "my_cells" not in text
