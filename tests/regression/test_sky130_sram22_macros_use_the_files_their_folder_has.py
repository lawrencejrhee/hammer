import importlib.resources
import json
from pathlib import Path

import pytest

from hammer.technology.sky130 import SKY130Tech
from tests.utils import sky130_scl_project as scl

SMALL, LARGE = "sram22_64x32m4w8", "sram22_1024x32m8w32"
CORNERS = ("ss_100C_1v60", "ff_n40C_1v95", "tt_025C_1v80")
LISTS = ("sram-cache.json", "extra/sram22/sram-cache.json")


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
