"""SkyWater's open cells and pads for the stand-in PDK of sky130_scl_project."""
import json
from pathlib import Path
from typing import Any, Dict

from hammer.vlsi import HammerDriver, HammerDriverOptions
from tests.utils import sky130_scl_project as scl

# The met3 ports on the core side of three pads: pad, pin and shape.
CORE_PORTS = [
    ("sky130_ef_io__vssa_hvc_clamped_pad", "VSSA", "0.495 -2.035 24.395 30.480"),
    ("sky130_ef_io__vssa_hvc_clamped_pad", "VSSA", "50.390 -2.035 74.290 34.725"),
    ("sky130_ef_io__vddio_hvc_clamped_pad", "VDDIO", "0.495 -2.035 24.395 17.765"),
    ("sky130_ef_io__vddio_hvc_clamped_pad", "VDDIO", "50.390 -2.035 74.290 17.765"),
    ("sky130_ef_io__vccd_lvc_clamped_pad", "VCCD", "0.500 -0.035 24.500 6.865"),
    ("sky130_ef_io__vccd_lvc_clamped_pad", "VCCD", "50.755 -0.035 74.700 6.865"),
]


def _macro(name: str, kind: str, body: str = "") -> str:
    return f"MACRO {name}\n  CLASS {kind} ;\n{body}END {name}\n\n"


def io_lef() -> str:
    """The pads of CORE_PORTS, each with a twin that has no clamp and the same ports, and the spacers."""
    out = "VERSION 5.7 ;\n"
    for pad, pin in dict.fromkeys((pad, pin) for pad, pin, _ in CORE_PORTS):
        ports = "".join(f"    PORT\n      LAYER met3 ;\n        RECT {rect} ;\n    END\n"
                        for name, _, rect in CORE_PORTS if name == pad)
        for name in (pad, pad.replace("_clamped", "")):
            out += _macro(name, "PAD POWER", f"  PIN {pin}\n{ports}  END {pin}\n")
    for name in ("disconnect_vccd_slice_5um", "disconnect_vdda_slice_5um",
                 "connect_vcchib_vccd_and_vswitch_vddio_slice_20um"):
        out += _macro(f"sky130_ef_io__{name}", "PAD SPACER")
    return out + "END LIBRARY\n"


def add_open_libraries(pdk: Path) -> Path:
    """Put sky130_fd_sc_hd and sky130_fd_io into the stand-in PDK and return its sky130A folder."""
    root = pdk / "sky130A"
    hd = root / "libs.ref" / "sky130_fd_sc_hd"
    tlef = (pdk / "sky130_scl" / "sky130_scl_9T_tech" / "lef" / "sky130_scl_9T.tlef").read_text()
    for name in ("ff_n40C_1v95", "ss_100C_1v60", "tt_025C_1v80"):
        scl.write(hd / "lib" / f"sky130_fd_sc_hd__{name}.lib", "library (cells) { }\n")
    for name in ("nom", "min"):
        scl.write(hd / "techlef" / f"sky130_fd_sc_hd__{name}.tlef", tlef)
    scl.write(hd / "lef" / "sky130_fd_sc_hd.lef", "VERSION 5.7 ;\nEND LIBRARY\n")
    scl.write(hd / "gds" / "sky130_fd_sc_hd.gds", "gds\n")
    scl.write(hd / "cdl" / "sky130_fd_sc_hd.cdl", "* cells\n")
    scl.write(hd / "verilog" / "sky130_fd_sc_hd.v", "// cells\n")
    scl.write(hd / "verilog" / "primitives.v", "// primitives\n")
    io = root / "libs.ref" / "sky130_fd_io"
    scl.write(io / "lib" / "sky130_ef_io__vssa_hvc_clamped_pad_tt_025C_1v80_3v30.lib", "library (pads) { }\n")
    scl.write(io / "lef" / "sky130_ef_io.lef", io_lef())
    scl.write(io / "lef" / "sky130_fd_io.lef", "VERSION 5.7 ;\nEND LIBRARY\n")
    for name in ("sky130_ef_io.gds", "sky130_fd_io.gds"):
        scl.write(io / "gds" / name, "gds\n")
    return root


def load(work: Path, settings: Dict[str, Any]) -> HammerDriver:
    """The driver for the design in work with more settings."""
    scl.write(work / "settings.json", json.dumps(settings))
    return HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(work / "design.yml"), str(work / "settings.json")],
        log_file=str(work / "log.txt"), obj_dir=str(work / "build")))
