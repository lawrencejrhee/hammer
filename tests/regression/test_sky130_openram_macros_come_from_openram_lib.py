import json
from pathlib import Path

import pytest

from hammer.technology.sky130 import SKY130Tech
from tests.utils import sky130_scl_project as scl

MACROS = ["sky130_sram_1kbyte_1rw1r_32x256_8", "sky130_sram_1kbyte_1rw1r_8x1024_8", "sky130_sram_2kbyte_1rw1r_32x512_8"]
MACRO = MACROS[1]
MEMORY = "  reg [DATA_WIDTH-1:0]    mem [0:RAM_DEPTH-1];\n"
BLOCK = "  always @(posedge clk0)\n    mem[0] = 0;\n"


@pytest.fixture
def work(tmp_path, monkeypatch):
    work = scl.project(tmp_path)
    scl.isolate(monkeypatch, work)
    return work


def _generate(work: Path, capsys, folder, name=MACRO):
    config = {"vlsi.inputs.sram_parameters": [{"name": name, "family": "1rw1r", "depth": "1024", "width": 8,
                                               "mask": "true", "vt": "svt", "mux": 1}]}
    if folder is not None:
        config["technology.sky130.openram_lib"] = folder
    output = work / "srams-output.json"
    log = scl.hammer(["-p", str(work / "design.yml"), "-p", str(scl.write(work / "srams.json", json.dumps(config))),
                      "-o", str(output), "--obj_dir", str(work / "build"), "sram_generator"], work, capsys)
    return [extra["library"] for extra in json.loads(output.read_text())["vlsi.technology.extra_libraries"]], log


def _macro(tmp_path: Path, name=MACRO, memory_first=False) -> Path:
    source = tmp_path / "openram" / name / name
    scl.write(Path(f"{source}_TT_1p8V_25C.lib"), "library (sram) { }\n")
    scl.write(Path(f"{source}.lvs.sp"), "M1 a b wmask0[0] d sky130_fd_pr__pfet_01v8 W=1\n"
                                        "M2 a b c d sky130_fd_pr__nfet_01v8 W=1\n")
    scl.write(Path(f"{source}.lef"), "VERSION 5.4 ;\n\nUNITS\n  DATABASE MICRONS 2000 ;\nEND UNITS\nMACRO sram\n")
    scl.write(Path(f"{source}.v"), "module sram(clk0);\n"
                                   + (MEMORY + BLOCK if memory_first else BLOCK + MEMORY) + "endmodule\n")
    return source


@pytest.mark.parametrize("name, memory_first, mask", [(MACRO, False, "wmask0"), (MACROS[0], True, "wmask0[0]")])
def test_openram_macros_are_loaded_with_the_changes_the_tools_need(tmp_path, work, capsys, name, memory_first, mask):
    source = _macro(tmp_path, name, memory_first)
    libraries, log = _generate(work, capsys, str(tmp_path / "openram"), name)
    cached = work / "build" / "tech-sky130-cache" / name / name
    assert len(libraries) == 3
    for library in libraries:
        assert {key: library[key] for key in ("name", "nldm_liberty_file", "gds_file", "lef_file", "spice_file",
                                              "verilog_sim")} == {
            "name": name, "nldm_liberty_file": f"{source}_TT_1p8V_25C.lib", "gds_file": f"{source}.gds",
            "lef_file": f"{cached}.lef", "spice_file": f"{cached}.lvs.sp", "verilog_sim": f"{cached}.v"}
    assert Path(f"{cached}.lvs.sp").read_text() == f"M1 a b {mask} d pshort W=1\nM2 a b c d nshort W=1\n"
    assert Path(f"{cached}.lef").read_text() == "VERSION 5.4 ;\n\nMACRO sram\n"
    assert Path(f"{cached}.v").read_text() == "module sram(clk0);\n" + MEMORY + BLOCK + "endmodule\n"
    warnings = [line for line in log.splitlines() if "has no library for corner" in line]
    assert len(warnings) == 2 and "ss_100C_1v60" in warnings[0] and "ff_n40C_1v95" in warnings[1]
    assert SKY130Tech.openram_sram_names() == MACROS


def test_an_openram_macro_without_its_library_is_reported(tmp_path, work, capsys):
    library = Path(f"{_macro(tmp_path)}_TT_1p8V_25C.lib")
    library.unlink()
    _, log = _generate(work, capsys, str(tmp_path / "openram"))
    assert f"SRAM {MACRO} has no library {library}" in log and "using" not in log


def test_an_openram_macro_without_its_netlist_stops_the_generator(tmp_path, work, capsys):
    Path(f"{_macro(tmp_path)}.lvs.sp").unlink()
    with pytest.raises(FileNotFoundError, match=f"SRAM file not found: .*{MACRO}.lvs.sp"):
        _generate(work, capsys, str(tmp_path / "openram"))


def test_an_openram_macro_without_the_folder_setting_stops_the_generator(work, capsys):
    with pytest.raises(ValueError, match="set technology.sky130.openram_lib"):
        _generate(work, capsys, None)


def test_an_openram_macro_without_a_folder_is_left_out_with_a_warning(tmp_path, work, capsys):
    libraries, log = _generate(work, capsys, str(tmp_path / "openram"))
    assert libraries == []
    assert f"{MACRO} is left out, there is no folder {tmp_path / 'openram' / MACRO}" in log
