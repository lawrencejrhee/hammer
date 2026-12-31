import json

import pytest

from hammer.config import load_config_from_string
from hammer.shell import design_register
from hammer.tech import HammerTechnologyUtils, filters
from hammer.vlsi import HammerDriver, HammerDriverOptions
from tests.utils import sky130_scl_project as scl

NAME = "sram22_64x32m4w8"


def _macros(folder, layout, merged):
    for suffix in (layout, "lef", "v", "spice"):
        path = folder / NAME / f"{NAME}.{suffix}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{suffix}\n")
    (folder / NAME / f"{NAME}_tt_025C_1v80.lib").write_text("lib\n")
    if merged:
        (folder / "sram22.spice").write_text("* all macros\n")
    return folder


def _libraries(text):
    config = load_config_from_string(text, is_yaml=True)
    return [extra["library"] for extra in config["vlsi.technology.extra_libraries"]]


@pytest.mark.parametrize("merged", [False, True])
@pytest.mark.parametrize("layout", ["gds", "gds.gz"])
def test_a_macro_has_its_layout_and_one_netlist(tmp_path, layout, merged) -> None:
    folder = _macros(tmp_path / "sram22", layout, merged)
    sram = design_register.resolve_sram22(NAME, str(folder))
    assert sram is not None
    for text in (design_register.emit_sky130_yml("top", 10.0, [sram]), design_register._emit_sky130_extras_yml([sram])):
        library, = _libraries(text)
        assert library["gds_file"] == f"{folder}/{NAME}/{NAME}.{layout}"
        assert library.get("spice_file") == (None if merged else f"{folder}/{NAME}/{NAME}.spice")


def test_a_macro_without_a_netlist_names_none(tmp_path) -> None:
    folder = _macros(tmp_path / "sram22", "gds", False)
    (folder / NAME / f"{NAME}.spice").unlink()
    sram = design_register.resolve_sram22(NAME, str(folder))
    assert sram is not None and "spice_file" not in _libraries(design_register.emit_sky130_yml("top", 10.0, [sram]))[0]


@pytest.mark.parametrize("merged", [False, True])
@pytest.mark.parametrize("emit", [lambda srams: design_register.emit_sky130_yml("top", 10.0, srams),
                                  design_register._emit_sky130_extras_yml])
def test_lvs_reads_one_netlist_from_the_folder_of_the_macros(tmp_path, monkeypatch, emit, merged) -> None:
    folder = _macros(tmp_path / "used", "gds", merged)
    other = _macros(tmp_path / "other", "gds", True)
    sram = design_register.resolve_sram22(NAME, str(folder))
    work = scl.project(tmp_path)
    scl.isolate(monkeypatch, work)
    environment = scl.write(work / "env.json", json.dumps({"technology.sky130.sram22_sky130_macros": str(other)}))
    registered = scl.write(work / "registered.yml", emit([sram]))
    driver = HammerDriver(HammerDriverOptions(
        environment_configs=[str(environment)],
        project_configs=[str(work / "design.yml"), str(work / "signoff.yml"), str(registered)],
        log_file=str(work / "log.txt"), obj_dir=str(work / "build")))
    assert driver.load_lvs_tool()
    text = "\n".join(driver.lvs_tool.schematic_files + driver.tech.read_libs(
        [filters.spice_filter], HammerTechnologyUtils.to_plain_item))
    netlist = folder / "sram22.spice" if merged else folder / NAME / f"{NAME}.spice"
    assert [line for line in text.splitlines() if "/other/" in line or "/used/" in line] == [str(netlist)]


def test_a_design_without_srams_names_no_folder() -> None:
    for text in (design_register.emit_sky130_yml("top", 10.0, []), design_register._emit_sky130_extras_yml([])):
        assert "sram22_sky130_macros" not in text


def test_a_macro_without_a_layout_is_not_installed(tmp_path) -> None:
    folder = _macros(tmp_path / "sram22", "gds", False)
    (folder / NAME / f"{NAME}.gds").unlink()
    assert design_register.resolve_sram22(NAME, str(folder)) is None
