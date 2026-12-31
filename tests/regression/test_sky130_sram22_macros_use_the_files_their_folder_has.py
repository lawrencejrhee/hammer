import importlib.resources
import json
from pathlib import Path

import pytest

from hammer.technology.sky130 import SKY130Tech
from tests.utils import sky130_scl_project as scl

SMALL, LARGE = "sram22_64x32m4w8", "sram22_1024x32m8w32"
CORNERS = ("ss_100C_1v60", "ff_n40C_1v95", "tt_025C_1v80")
LISTS = ("sram-cache.json", "extra/sram22/sram-cache.json")
TOOL = "hammer.technology.sky130.sram_compiler"


def _macros(folder: Path, names=(SMALL,), corners=CORNERS, merged=False, extractions=(".rc",)) -> Path:
    for name in names:
        for suffix in (".lef", ".gds", ".v", ".spice"):
            scl.write(folder / name / (name + suffix), f"{name}\n")
        for library in [f"{name}_{corner}{extraction}" for corner in corners for extraction in extractions]:
            scl.write(folder / name / f"{library}.lib", f"library ({library}) {{ }}\n")
    if merged:
        scl.write(folder / "sram22.spice", "* all macros\n")
    return folder


def _config(work: Path, folder, names=()) -> list:
    config = {"technology.sky130.sram22_sky130_macros": folder and str(folder),
              "vlsi.inputs.sram_parameters": [
                  {"name": name, "family": "1rw", "depth": "64", "width": 32, "mask": "true", "vt": "svt", "mux": 4}
                  for name in names]}
    return ["-p", str(scl.write(work / "srams.json", json.dumps(config)))]


def _generate(work: Path, capsys, folder, names):
    output = work / "srams-output.json"
    log = scl.hammer(["-p", str(work / "design.yml")] + _config(work, folder, names)
                     + ["-o", str(output), "--obj_dir", str(work / "build"), "sram_generator"], work, capsys)
    libraries = [extra["library"] for extra in json.loads(output.read_text())["vlsi.technology.extra_libraries"]]
    return libraries, [line for line in log.splitlines() if "sram22_" in line and "Compiling" not in line]


@pytest.fixture
def work(tmp_path, monkeypatch):
    work = scl.project(tmp_path)
    scl.isolate(monkeypatch, work)
    return work


@pytest.mark.parametrize("merged", [False, True])
@pytest.mark.parametrize("names", [(), (SMALL,)])
def test_lvs_reads_sram22_spice_or_the_netlist_of_each_macro(tmp_path, work, capsys, names, merged):
    folder = _macros(tmp_path / "sram22", merged=merged)
    _generate(work, capsys, folder, names)
    control = scl.lvs_control_file(work, tmp_path / "build", capsys,
                                   _config(work, folder, names) + ["-p", str(work / "srams-output.json")])
    macros = [folder / "sram22.spice"] if merged else [folder / name / f"{name}.spice" for name in names]
    assert [line for line in control.splitlines() if str(folder) in line] == \
        [f'schematic_path "{path}" spice;' for path in macros]


def test_a_macro_takes_its_typical_library_for_a_corner_it_has_none_for(tmp_path, work, capsys):
    folder = _macros(tmp_path / "sram22", corners=("tt_025C_1v80", "ff_n40C_1v95"))
    libraries, log = _generate(work, capsys, folder, [SMALL])
    typical = f"{folder}/{SMALL}/{SMALL}_tt_025C_1v80.rc.lib"
    assert [library["nldm_liberty_file"] for library in libraries] == \
        [typical, f"{folder}/{SMALL}/{SMALL}_ff_n40C_1v95.rc.lib", typical]
    assert [library["corner"]["nmos"] for library in libraries] == ["slow", "fast", "typical"]
    assert len(log) == 1 and SMALL in log[0] and "ss_100C_1v60" in log[0]


def test_a_macro_takes_the_library_of_its_corner_with_the_most_extraction(tmp_path, work, capsys):
    folder, extractions = tmp_path / "sram22", (".rcc", ".rc", ".c", "")
    names = [f"sram22_{size}" for size in ("64x24m4w24", "64x32m4w8", "256x32m4w8", "512x32m4w8")]
    for i, name in enumerate(names):
        _macros(folder, [name], ("ss_100C_1v60", "tt_025C_1v80"), extractions=extractions[i:])
        _macros(folder, [name], ("ff_n40C_1v95",), extractions=[""])
    libraries, log = _generate(work, capsys, folder, names)
    used = [f"{name}_ss_100C_1v60{most}.lib" for name, most in zip(names, extractions)]
    used += [f"{name}_ff_n40C_1v95.lib" for name in names]
    used += [f"{name}_tt_025C_1v80{most}.lib" for name, most in zip(names, extractions)]
    assert [Path(library["nldm_liberty_file"]).name for library in libraries] == used
    assert log == []


def test_a_macro_without_any_library_is_reported_for_each_corner(tmp_path, work, capsys):
    folder = _macros(tmp_path / "sram22", corners=())
    libraries, log = _generate(work, capsys, folder, [SMALL])
    assert [library["nldm_liberty_file"] for library in libraries] == \
        [f"{folder}/{SMALL}/{SMALL}_{corner}.lib" for corner in CORNERS]
    assert len(log) == 3
    assert all(f"SRAM {SMALL} has no library for corner {corner}" in line for corner, line in zip(CORNERS, log))


@pytest.mark.parametrize("files, used", [(("gds", "gds.gz"), "gds"), (("gds.gz",), "gds.gz"), ((), "gds")])
def test_a_macro_takes_its_packed_layout_when_it_has_no_other(tmp_path, work, capsys, files, used):
    folder = _macros(tmp_path / "sram22")
    (folder / SMALL / f"{SMALL}.gds").unlink()
    for suffix in files:
        scl.write(folder / SMALL / f"{SMALL}.{suffix}", "layout\n")
    libraries, _ = _generate(work, capsys, folder, [SMALL])
    assert {library["gds_file"] for library in libraries} == {f"{folder}/{SMALL}/{SMALL}.{used}"}


@pytest.mark.parametrize("version", LISTS)
@pytest.mark.parametrize("pins", ["clk,we,wmask,addr,din,dout", "clk,rstb,ce,we,wmask,addr,din,dout"])
def test_a_list_for_another_version_of_the_macros_gives_one_warning(tmp_path, work, capsys, version, pins):
    folder = _macros(tmp_path / "sram22", names=(SMALL, "sram22_256x32m4w8"))
    for macro in folder.iterdir():
        (macro / f"{macro.name}.v").write_text(f"module {macro.name}(\n  {pins}\n);\nendmodule\n")
    text = importlib.resources.files("hammer.technology.sky130").joinpath(version).read_text()
    used = scl.write(work / "used.json", json.dumps([
        sram for sram in json.loads(text) if sram["name"] in (SMALL, "sram22_256x32m4w8")]))
    config = scl.write(work / "list.json", json.dumps({
        "technology.sky130.sram22_sky130_macros": str(folder), "vlsi.inputs.sram_parameters": str(used),
        "vlsi.inputs.sram_parameters_meta": ["transclude", "json2list"]}))
    log = scl.hammer(["-p", str(work / "design.yml"), "-p", str(config), "-o", str(work / "srams-output.json"),
                      "--obj_dir", str(work / "build"), "sram_generator"], work, capsys)
    warnings = [line for line in log.splitlines() if "differ in the pins" in line]
    fits = ("rstb" in pins) == (version == "sram-cache.json")
    assert len(warnings) == (0 if fits else 1)
    assert fits or "pins ce, rstb. " in warnings[0]


def _generate_from_list(work: Path, capsys, folder: Path, installed: str, srams: list, tool: str = TOOL):
    """Generate the SRAMs of a list with the macros of the version that the list installed describes."""
    for sram in _list(installed):
        _macros(folder, [sram["name"]])
        pins = "clk,rstb,ce,we,wmask,addr,din,dout" if installed == LISTS[0] else "clk,we,wmask,addr,din,dout"
        (folder / sram["name"] / f"{sram['name']}.v").write_text(f"module {sram['name']}(\n  {pins}\n);\nendmodule\n")
    config = scl.write(work / "list.json", json.dumps({
        "technology.sky130.sram22_sky130_macros": str(folder),
        "vlsi.inputs.sram_parameters": str(scl.write(work / "used.json", json.dumps(srams))),
        "vlsi.inputs.sram_parameters_meta": ["transclude", "json2list"], "vlsi.core.sram_generator_tool": tool}))
    log = scl.hammer(["-p", str(work / "design.yml"), "-p", str(config), "-o", str(work / "srams-output.json"),
                      "--obj_dir", str(work / "build"), "sram_generator"], work, capsys)
    libraries = json.loads((work / "srams-output.json").read_text())["vlsi.technology.extra_libraries"]
    return {extra["library"]["name"] for extra in libraries}, log


def _list(version: str) -> list:
    return json.loads(importlib.resources.files("hammer.technology.sky130").joinpath(version).read_text())


@pytest.mark.parametrize("installed", LISTS)
@pytest.mark.parametrize("version", LISTS)
def test_a_project_with_a_whole_list_gets_the_macros_that_are_installed(tmp_path, work, capsys, version, installed):
    names, log = _generate_from_list(work, capsys, tmp_path / "sram22", installed, _list(version))
    assert names == {sram["name"] for sram in _list(installed)}
    assert "is left out" not in log
    # A design that Chipyard made from the other list still has the wrong pins.
    assert log.count("differ in the pins ce, rstb. ") == (version != installed)


@pytest.mark.parametrize("change", ["shorter", "another entry"])
def test_a_list_of_the_project_itself_is_not_replaced(tmp_path, work, capsys, change):
    own = _list(LISTS[0])
    if change == "shorter":
        own = [sram for sram in own if sram["name"] != "sram22_64x32m4w8"]
    else:
        own[0]["vt"] = "lvt"
    names, log = _generate_from_list(work, capsys, tmp_path / "sram22", LISTS[1], own)
    assert names == {sram["name"] for sram in own} & {sram["name"] for sram in _list(LISTS[1])}
    assert "differ in the pins ce, rstb. " in log


def test_installed_macros_that_only_the_given_list_has_stay_when_it_is_replaced(tmp_path, work, capsys):
    folder = tmp_path / "sram22"
    _macros(folder, [LARGE])
    names, _ = _generate_from_list(work, capsys, folder, LISTS[0], _list(LISTS[1]))
    assert names == {LARGE} | {sram["name"] for sram in _list(LISTS[0])}


def test_a_generator_that_extends_this_one_can_have_other_srams(tmp_path, work, capsys, monkeypatch):
    scl.write(tmp_path / "plugins" / "my_srams" / "__init__.py", """
from hammer.technology.sky130.sram_compiler import SKY130SRAMGenerator


class MySRAMs(SKY130SRAMGenerator):
    def generate_sram(self, params, corner):
        extra = super().generate_sram(params._replace(name="sram22_64x32m4w8"), corner)
        extra.library.name = params.name
        return extra


tool = MySRAMs
""")
    monkeypatch.syspath_prepend(str(tmp_path / "plugins"))
    names, _ = _generate_from_list(work, capsys, tmp_path / "sram22", LISTS[0],
                                   [{**_list(LISTS[0])[0], "name": "my_sram_64x32"}], "my_srams")
    assert names == {"my_sram_64x32"}


def test_other_srams_of_the_project_stay_when_the_list_is_replaced(tmp_path, work, capsys):
    folder, own = tmp_path / "sram22", {**_list(LISTS[1])[0], "name": "sram22_8x8m4w8"}
    _macros(folder, [own["name"]])
    (folder / own["name"] / f"{own['name']}.v").write_text("module m(clk,we,wmask,addr,din,dout);\nendmodule\n")
    names, _ = _generate_from_list(work, capsys, folder, LISTS[1], [own] + _list(LISTS[0]))
    assert names == {own["name"]} | {sram["name"] for sram in _list(LISTS[1])}


def test_a_macro_without_a_folder_is_left_out_with_a_warning(tmp_path, work, capsys):
    folder = _macros(tmp_path / "sram22")
    libraries, log = _generate(work, capsys, folder, [LARGE, SMALL])
    assert [library["name"] for library in libraries] == [SMALL] * 3
    assert len(log) == 1 and LARGE in log[0] and str(folder / LARGE) in log[0]


def test_an_sram_of_another_family_stops_the_generator(tmp_path, work, capsys):
    with pytest.raises(ValueError, match="my_sram_64x32 is not supported"):
        _generate(work, capsys, _macros(tmp_path / "sram22"), [SMALL, "my_sram_64x32"])


def test_a_macro_without_a_folder_setting_stops_the_generator(work, capsys):
    with pytest.raises(ValueError, match="set technology.sky130.sram22_sky130_macros"):
        _generate(work, capsys, None, [SMALL])


def test_each_list_describes_the_macros_of_its_checkouts():
    package = importlib.resources.files("hammer.technology.sky130")
    new, old = (json.loads(package.joinpath(name).read_text()) for name in LISTS)
    assert len(new) == 19 and not {"sram22_4096x8m8w1", "sram22_4096x32m8w8"} & {sram["name"] for sram in new}
    assert sorted(sram["name"] for sram in old) == sorted("sram22_" + size for size in (
        "64x4m4w2", "64x24m4w24", "64x32m4w8", "64x32m4w32", "256x32m4w8", "512x32m4w8", "512x32m4w32", "512x64m4w8",
        "1024x32m8w8", "1024x32m8w32", "2048x32m8w8"))
    for srams, has_enable_and_reset in ((new, True), (old, False)):
        for sram in srams:
            assert ("chip enable port name" in sram["ports"][0]) is has_enable_and_reset
            assert ("extra ports" in sram) is has_enable_and_reset


def test_the_srams_of_every_checkout_are_boxed():
    package = importlib.resources.files("hammer.technology.sky130")
    listed = {sram["name"] for name in LISTS
              for sram in json.loads(package.joinpath(name).read_text())}
    names = SKY130Tech.sky130_sram_names()
    assert len(names) == len(set(names))
    assert set(names) == listed | {"sram22_4096x8m8w1", "sram22_4096x8m8w8", "sram22_4096x32m8w8"}
