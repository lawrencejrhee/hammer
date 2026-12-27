import json
from pathlib import Path
from typing import Dict, List

import pytest

from hammer.synthesis.genus import Genus
from hammer.vlsi import HammerDriver, HammerDriverOptions
from tests.utils import sky130_scl_project as scl

CORNERS = {"ss_100C_1v60": ("setup", "1.60 V", "100 C"), "ff_n40C_1v95": ("hold", "1.95 V", "-40 C"),
           "tt_025C_1v80": ("extra", "1.80 V", "25 C"), "ss_n40C_1v60": ("extra", "1.60 V", "-40 C")}
# The IO libs that each corner gets. In the last corner the PDK has no lib at the usual IO supply, or none with internal
# power. The name of the last tt lib says more than cell and corner, so it stays next to the usual one.
IO_LIBS = {
    "ss_100C_1v60": ["sky130_ef_io__gpiov2_pad_wrapped_ss_ss_100C_1v60_3v00",
                     "sky130_ef_io__vccd_lvc_clamped_pad_ss_100C_1v60_3v00_3v00",
                     "sky130_fd_io__top_analog_pad_ss_100C_1v60_3v00"],
    "ff_n40C_1v95": ["sky130_ef_io__gpiov2_pad_wrapped_ff_ff_n40C_1v95_5v50",
                     "sky130_ef_io__vccd_lvc_clamped_pad_ff_n40C_1v95_5v50_5v50",
                     "sky130_fd_io__top_analog_pad_ff_n40C_1v95_5v50"],
    "tt_025C_1v80": ["sky130_ef_io__gpiov2_pad_wrapped_tt_tt_025C_1v80_3v30",
                     "sky130_ef_io__vccd_lvc_clamped_pad_tt_025C_1v80_3v30_3v30",
                     "sky130_fd_io__top_analog_pad_tt_025C_1v80_3v30",
                     "sky130_fd_io__top_analog_pad_tt_025C_1v80_3v30_extracted"],
    "ss_n40C_1v60": ["sky130_ef_io__gpiov2_pad_wrapped_ss_ss_n40C_1v60_1v65",
                     "sky130_ef_io__vccd_lvc_clamped_pad_ss_n40C_1v60_1v65_1v65",
                     "sky130_fd_io__top_analog_pad_ss_n40C_1v60_5v50_1v65",
                     "sky130_fd_io__top_gpiov2_ss_ss_n40C_1v60_1v65_nointpwr"],
}
OTHER_IO_LIBS = [
    "sky130_ef_io__gpiov2_pad_wrapped_ff_ff_n40C_1v95_5v50_nointpwr",
    "sky130_ef_io__gpiov2_pad_wrapped_ff_ss_100C_1v95_1v65",
    "sky130_ef_io__gpiov2_pad_wrapped_ss_ff_100C_1v60_5v50",
    "sky130_ef_io__gpiov2_pad_wrapped_ss_ss_100C_1v60_1v65",
    "sky130_ef_io__gpiov2_pad_wrapped_ss_ss_n40C_1v60_3v00_nointpwr",
    "sky130_ef_io__gpiov2_pad_wrapped_tt_tt_025C_1v80_3v30_nointpwr",
    "sky130_ef_io__vccd_lvc_clamped_pad_ff_n40C_1v95_5v50_1v65",
    "sky130_ef_io__vccd_lvc_clamped_pad_ss_100C_1v60_1v65_1v65",
    "sky130_ef_io__vccd_lvc_clamped_pad_ss_100C_1v60_5v50_1v65",
    "sky130_ef_io__vccd_lvc_clamped_pad_ss_n40C_1v60_5v50_1v65",
    "sky130_ef_io__vccd_lvc_clamped_pad_tt_025C_1v80_1v80_3v30",
    "sky130_fd_io__top_analog_pad_ff_100C_1v60_5v50",
    "sky130_fd_io__top_analog_pad_ff_n40C_1v60_5v50",
    "sky130_fd_io__top_analog_pad_ff_n40C_1v95_5v50_1v65",
    "sky130_fd_io__top_analog_pad_ss_100C_1v60_1v65",
    "sky130_fd_io__top_analog_pad_ss_n40C_1v95_1v95",
    "sky130_fd_io__top_analog_pad_tt_025C_1v80_1v80",
    "sky130_fd_io__top_analog_pad_tt_025C_1v80_3v00",
    "sky130_fd_io__top_analog_pad_tt_025C_1v80_5v50",
    "sky130_fd_io__top_gpiov2_ss_ff_n40C_1v60_5v50",
    "sky130_ef_io__analog_stubs",
]
CELL_LIBS = ["ss_100C_1v60", "ff_n40C_1v95", "ff_n40C_1v95_ccsnoise", "tt_025C_1v80", "ss_n40C_1v60",
             "ss_n40C_1v60_ccsnoise"]


def _macro(name: str, kind: str, body: str = "") -> str:
    return f"MACRO {name}\n  CLASS {kind} ;\n{body}END {name}\n"


def _io_lef() -> str:
    out = "VERSION 5.7 ;\n"
    for pin, rects in (("VSSA", ("0.495 -2.035 24.395 30.480", "50.390 -2.035 74.290 34.725")),
                       ("VDDIO", ("0.495 -2.035 24.395 17.765", "50.390 -2.035 74.290 17.765")),
                       ("VCCD", ("0.500 -0.035 24.500 6.865", "50.755 -0.035 74.700 6.865"))):
        ports = "".join(f"    PORT\n      LAYER met3 ;\n        RECT {rect} ;\n    END\n" for rect in rects)
        out += _macro(f"sky130_ef_io__{pin.lower()}_pad", "PAD POWER", f"  PIN {pin}\n{ports}  END {pin}\n")
    for name in ("disconnect_vccd_slice_5um", "disconnect_vdda_slice_5um",
                 "connect_vcchib_vccd_and_vswitch_vddio_slice_20um"):
        out += _macro(f"sky130_ef_io__{name}", "PAD SPACER")
    return out + "END LIBRARY\n"


def _genus(tmp_path: Path, stdcell_library: str) -> Genus:
    work = scl.project(tmp_path)
    tlef = (tmp_path / "pdk" / "sky130_scl" / "sky130_scl_9T_tech" / "lef" / "sky130_scl_9T.tlef").read_text()
    hd = tmp_path / "pdk" / "sky130A" / "libs.ref" / "sky130_fd_sc_hd"
    for name in CELL_LIBS:
        scl.write(hd / "lib" / f"sky130_fd_sc_hd__{name}.lib", "library (cells) { }\n")
    for name in ("nom", "min"):
        scl.write(hd / "techlef" / f"sky130_fd_sc_hd__{name}.tlef", tlef)
    scl.write(hd / "cdl" / "sky130_fd_sc_hd.cdl", "* cells\n")
    scl.write(hd / "verilog" / "sky130_fd_sc_hd.v", "// cells\n")
    scl.write(hd / "verilog" / "primitives.v", "// primitives\n")
    io = hd.parent / "sky130_fd_io"
    for name in OTHER_IO_LIBS + [name for names in IO_LIBS.values() for name in names]:
        scl.write(io / "lib" / f"{name}.lib", "library (pads) { }\n")
    scl.write(io / "lef" / "sky130_ef_io.lef", _io_lef())
    settings = {"vlsi.core.synthesis_tool": "hammer.synthesis.genus",
                "technology.sky130.stdcell_library": stdcell_library,
                "vlsi.inputs.mmmc_corners": [{"name": name, "type": kind, "voltage": voltage, "temp": temp}
                                             for name, (kind, voltage, temp) in CORNERS.items()]}
    scl.write(work / "settings.json", json.dumps(settings))
    driver = HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(work / "design.yml"), str(work / "settings.json")],
        log_file=str(work / "log.txt"), obj_dir=str(work / "build")))
    assert driver.load_synthesis_tool()
    assert isinstance(driver.syn_tool, Genus)
    return driver.syn_tool


def _libs(genus: Genus, *cells: str) -> Dict[str, List[str]]:
    """The libs of the given cells that Genus reads for each corner."""
    return {corner.name: [Path(lib).stem for lib in genus.get_timing_libs(corner).split()
                          if Path(lib).name.startswith(cells)]
            for corner in genus.get_mmmc_corners()}


@pytest.mark.parametrize("stdcell_library", ["sky130_fd_sc_hd", "sky130_scl"])
def test_a_pad_has_one_lib_per_corner_at_its_usual_io_supply(tmp_path, stdcell_library) -> None:
    assert _libs(_genus(tmp_path, stdcell_library), "sky130_ef_io__", "sky130_fd_io__") == IO_LIBS


def test_a_standard_cell_has_one_lib_per_corner_with_noise_data_where_the_pdk_has_it(tmp_path) -> None:
    assert _libs(_genus(tmp_path, "sky130_fd_sc_hd"), "sky130_fd_sc_hd__") == {
        "ss_100C_1v60": ["sky130_fd_sc_hd__ss_100C_1v60"],
        "ff_n40C_1v95": ["sky130_fd_sc_hd__ff_n40C_1v95_ccsnoise"],
        "tt_025C_1v80": ["sky130_fd_sc_hd__tt_025C_1v80"],
        "ss_n40C_1v60": ["sky130_fd_sc_hd__ss_n40C_1v60_ccsnoise"],
    }


def test_no_tap_cell_is_in_the_netlist_for_lvs(tmp_path) -> None:
    taps = {f"sky130_fd_sc_hd__{name}" for name in ("tap_1", "tap_2", "tapvgnd_1", "tapvgnd2_1", "tapvpwrvgnd_1")}
    assert taps <= set(_genus(tmp_path, "sky130_fd_sc_hd").get_physical_only_cells())
