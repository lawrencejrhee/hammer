import json
import textwrap
from pathlib import Path
from typing import Any, Dict

import pytest

from hammer.vlsi import HammerDriver, HammerDriverOptions

SPECIFY = "specify\n(SHORT => VPWR) = (0:0:0,0:0:0,0:0:0,0:0:0,0:0:0,0:0:0);\nendspecify\n"
CDL = """* Copyright 2020 The SkyWater PDK Authors
.SUBCKT sky130_fd_sc_hd__dfxtp_1 CLK D VGND VNB VPB VPWR Q
MI1 n1 CLK VGND VNB special_nfet_01v8 m=1 w=0.36 l=0.15
MI2 n1 D VPWR VPB pfet_01v8_hvt m=1 w=0.42 l=0.15
.ENDS sky130_fd_sc_hd__dfxtp_1
"""
MET3 = {
    "VSSA": ("0.495 -2.035 24.395 30.480", "50.390 -2.035 74.290 34.725"),
    "VDDIO": ("0.495 -2.035 24.395 17.765", "50.390 -2.035 74.290 17.765"),
    "VCCD": ("0.500 -0.035 24.500 6.865", "50.755 -0.035 74.700 6.865"),
}


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _tlef() -> str:
    out = ["VERSION 5.7 ;", "LAYER pwell", "  TYPE MASTERSLICE ;", "END pwell"]
    for i, name in enumerate(("li1", "met1", "met2", "met3", "met4", "met5")):
        out += [f"LAYER {name}", "  TYPE ROUTING ;", f"  DIRECTION {('VERTICAL', 'HORIZONTAL')[i % 2]} ;",
                "  PITCH 0.46 ;", "  OFFSET 0.23 ;", "  WIDTH 0.17 ;", "  SPACINGTABLE",
                "    PARALLELRUNLENGTH 0.0000", "    WIDTH 0.0000 0.17 ;", f"END {name}"]
    return "\n".join(out + ["END LIBRARY", ""])


def _verilog(bleeder_specify: str, sleep_net: str, other_cell: str = "SLEEPB_delayed") -> str:
    """Cell models whose bleeder has the given timing without power pins, and whose latch uses sleep_net."""
    return f"""`ifndef USE_POWER_PINS
`ifndef SKY130_FD_SC_HD__LPFLOW_BLEEDER_1_TIMING_V
`define SKY130_FD_SC_HD__LPFLOW_BLEEDER_1_TIMING_V
module sky130_fd_sc_hd__lpflow_bleeder_1 (SHORT);
    input wire SHORT;
    /* without power supplies
     * there is nothing to specify here
     */
{bleeder_specify}endmodule
`endif  // SKY130_FD_SC_HD__LPFLOW_BLEEDER_1_TIMING_V
`else
`ifndef SKY130_FD_SC_HD__LPFLOW_BLEEDER_1_TIMING_PP_V
`define SKY130_FD_SC_HD__LPFLOW_BLEEDER_1_TIMING_PP_V
module sky130_fd_sc_hd__lpflow_bleeder_1 (SHORT, VPWR);
    input wire SHORT;
    inout VPWR ;
{SPECIFY}endmodule
`endif  // SKY130_FD_SC_HD__LPFLOW_BLEEDER_1_TIMING_PP_V
`endif

module sky130_fd_sc_hd__lpflow_inputisolatch_1 (Q, D, SLEEP_B);
    output Q;
    input D, SLEEP_B;
    reg notifier;
    wire SLEEP_B_delayed;
    wire D_delayed;
    buf buf0 (Q, D_delayed);
specify
$setuphold ( negedge SLEEP_B , posedge D , 0:0:0 , 0:0:0 , notifier , , , {sleep_net} , D_delayed ) ;
$setuphold ( negedge SLEEP_B , negedge D , 0:0:0 , 0:0:0 , notifier , , , {sleep_net} , D_delayed ) ;
endspecify
endmodule

module other_cell (Q, SLEEP_B);
    output Q;
    input SLEEP_B;
    wire SLEEPB_delayed;
    buf buf0 (Q, {other_cell});
endmodule
"""


def _macro(name: str, body: str, end: str) -> str:
    return f"MACRO {name}\n{body}  SIZE 75.000 BY 197.965 ;\nEND {end or name}\n"


def _pad(pin: str) -> str:
    ports = "".join(f"    PORT\n      LAYER met3 ;\n        RECT {rect} ;\n    END\n" for rect in MET3[pin])
    return f"  CLASS PAD POWER ;\n  PIN {pin}\n    DIRECTION INOUT ;\n{ports}  END {pin}\n"


def _io_lef(analog_esd_end: str = "", analog_end: str = "") -> str:
    """An IO LEF whose two analog pads end with the given names, or with their own."""
    out = "VERSION 5.7 ;\nPROPERTYDEFINITIONS\n  MACRO kind STRING ;\nEND PROPERTYDEFINITIONS\n"
    for pin in MET3:
        out += _macro(f"sky130_ef_io__{pin.lower()}_pad", _pad(pin), "")
    out += _macro("sky130_ef_io__analog_esd_pad", "  CLASS PAD ;\n", analog_esd_end)
    out += _macro("sky130_ef_io__analog_pad", "  CLASS PAD ;\n", analog_end)
    for name in ("disconnect_vccd_slice_5um", "disconnect_vdda_slice_5um",
                 "connect_vcchib_vccd_and_vswitch_vddio_slice_20um"):
        out += _macro(f"sky130_ef_io__{name}", "  CLASS PAD SPACER ;\n", "")
    return out + "END LIBRARY\n"


def _pdk(tmp_path: Path, verilog: str, io_lef: str) -> Path:
    root = tmp_path / "pdk" / "sky130A"
    hd = root / "libs.ref" / "sky130_fd_sc_hd"
    _write(hd / "lib" / "sky130_fd_sc_hd__tt_025C_1v80.lib", "library (sky130_fd_sc_hd__tt_025C_1v80) { }\n")
    _write(hd / "techlef" / "sky130_fd_sc_hd__nom.tlef", _tlef())
    _write(hd / "techlef" / "sky130_fd_sc_hd__min.tlef", _tlef())
    _write(hd / "cdl" / "sky130_fd_sc_hd.cdl", CDL)
    _write(hd / "verilog" / "sky130_fd_sc_hd.v", verilog)
    _write(hd / "verilog" / "primitives.v", "// primitives\n")
    io = root / "libs.ref" / "sky130_fd_io"
    _write(io / "lef" / "sky130_ef_io.lef", io_lef)
    for name in ("gds", "lib"):
        (io / name).mkdir()
    return root


def _cache(tmp_path: Path, pdk: Path, **settings: Any) -> Path:
    """Load the technology and return the folder with the files that the tools read."""
    config: Dict[str, Any] = {"vlsi.core.technology": "hammer.technology.sky130",
                              "technology.sky130.sky130A": str(pdk)}
    config.update(settings)
    project = _write(tmp_path / "project.json", json.dumps(config))
    driver = HammerDriver(HammerDriverOptions(environment_configs=[], project_configs=[str(project)],
                                              log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "build")))
    assert driver.tech is not None
    return Path(driver.tech.cache_dir)


def _met3_as_core(lef: str) -> str:
    return lef.replace("    PORT\n", "    PORT\n      CLASS CORE ;\n")


@pytest.mark.parametrize("indent", ["", "    "])
def test_the_mistakes_of_older_pdk_builds_are_repaired_also_in_a_cache_that_has_them(tmp_path, indent) -> None:
    broken = _verilog(textwrap.indent(SPECIFY, indent), "SLEEPB_delayed", "SLEEP_B_delayed")
    lef = _io_lef("sky130_ef_io__analog_pad", "sky130_ef_io__analog_noesd_pad")
    pdk = _pdk(tmp_path, broken, lef)
    earlier = tmp_path / "build" / "tech-sky130-cache"
    _write(earlier / "sky130_fd_sc_hd.v", broken)
    _write(earlier / "sky130_ef_io.lef", lef)
    cache = _cache(tmp_path, pdk)
    assert cache == earlier
    assert (cache / "sky130_fd_sc_hd.v").read_text() == _verilog("", "SLEEP_B_delayed")
    assert (cache / "sky130_ef_io.lef").read_text() == _met3_as_core(_io_lef())


def test_files_without_the_mistakes_stay_as_they_are(tmp_path) -> None:
    good = _verilog("", "SLEEP_B_delayed")
    cache = _cache(tmp_path, _pdk(tmp_path, good, _io_lef()))
    assert (cache / "sky130_fd_sc_hd.v").read_text() == good
    assert (cache / "sky130_ef_io.lef").read_text() == _met3_as_core(_io_lef())


@pytest.mark.parametrize("lvs_tool", ["hammer.lvs.icv", "my_project.lvs", "hammer.lvs.pegasus", "hammer.lvs.calibre"])
def test_the_cell_netlist_says_that_its_sizes_are_in_microns(tmp_path, lvs_tool) -> None:
    cache = _cache(tmp_path, _pdk(tmp_path, "// cells\n", _io_lef()), **{"vlsi.core.lvs_tool": lvs_tool})
    scale, *cells = (cache / "sky130_fd_sc_hd.cdl").read_text().splitlines(keepends=True)
    assert scale == "*.SCALE MICRON\n"
    if lvs_tool in ("hammer.lvs.icv", "my_project.lvs"):
        assert "".join(cells) == CDL


def test_netgen_reads_the_netlist_of_the_pdk(tmp_path) -> None:
    pdk = _pdk(tmp_path, "// cells\n", _io_lef())
    stale = _write(tmp_path / "build" / "tech-sky130-cache" / "sky130_fd_sc_hd.cdl", "*.SCALE MICRON\n" + CDL)
    _cache(tmp_path, pdk, **{"vlsi.core.lvs_tool": "hammer.lvs.netgen"})
    assert not stale.exists()
