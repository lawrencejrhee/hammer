import re
from pathlib import Path
from typing import Any, List

import hammer.technology.sky130 as sky130
from hammer.par.innovus import Innovus
from tests.utils import sky130_open_pdk, sky130_scl_project as scl

TEMPLATE = Path(sky130.__file__).parent / "extra" / "efabless_template.io"
# What follows read_io_file for a chip whose core nets are VCORE and GCORE.
RING = """
connect_global_net VDDA -type pg_pin -pin_base_name VDDA -verbose
connect_global_net VDDIO -type pg_pin -pin_base_name VDDIO* -verbose
connect_global_net VCORE -type pg_pin -pin_base_name VCCD* -verbose
connect_global_net VCORE -type pg_pin -pin_base_name VCCHIB -verbose
connect_global_net VCORE -type pg_pin -pin_base_name VSWITCH -verbose
connect_global_net GCORE -type pg_pin -pin_base_name VSSA -verbose
connect_global_net GCORE -type pg_pin -pin_base_name VSSIO* -verbose
connect_global_net GCORE -type pg_pin -pin_base_name VSSD* -verbose
set io_fillers {sky130_ef_io__connect_vcchib_vccd_and_vswitch_vddio_slice_20um sky130_ef_io__com_bus_slice_10um \
sky130_ef_io__com_bus_slice_5um sky130_ef_io__com_bus_slice_1um}
add_io_fillers -prefix IO_FILLER -io_ring 1 -cells $io_fillers -side top -filler_orient r0
add_io_fillers -prefix IO_FILLER -io_ring 1 -cells $io_fillers -side right -filler_orient r270
add_io_fillers -prefix IO_FILLER -io_ring 1 -cells $io_fillers -side bottom -filler_orient r180
add_io_fillers -prefix IO_FILLER -io_ring 1 -cells $io_fillers -side left -filler_orient r90
set io_filler_insts [get_db insts IO_FILLER_*]
set_db $io_filler_insts .place_status fixed
add_rings -follow io -layer met5 -nets { VCORE GCORE } -offset 40 -width 13 -spacing 3
route_special -connect pad_pin -nets { VCORE GCORE } -detailed_log
set_dont_touch [get_db [get_db pins -if {.name == *TIE*ESD}] .net]
""".strip().splitlines()


def _innovus_lines(tmp_path: Path, **settings: Any) -> List[str]:
    """The commands that the ring hook gives Innovus."""
    from hammer.technology.sky130 import efabless_ring_io
    tool = sky130_open_pdk.load(scl.project(tmp_path), {
        "vlsi.core.par_tool": "hammer.par.innovus",
        "vlsi.inputs.supplies.power": [{"name": "VRING", "pins": ["VRING"], "tie": "VCORE"},
                                       {"name": "VCORE", "pins": ["VCORE"]}],
        "vlsi.inputs.supplies.ground": [{"name": "GRING", "pins": ["GRING"], "tie": "GCORE"},
                                        {"name": "GCORE", "pins": ["GCORE"]}],
        "par.inputs": {"input_files": ["chip_top.mapped.v"], "top_module": "chip_top"},
        **{f"technology.sky130.{key}": value for key, value in settings.items()},
    })
    assert tool.load_par_tool()
    assert isinstance(tool.par_tool, Innovus)
    assert efabless_ring_io(tool.par_tool)
    lines = "\n".join(tool.par_tool.output).splitlines()
    return [line for line in lines if line.strip() and not line.startswith("#")]


def test_the_ring_hook_builds_the_ring_of_the_template_by_default(tmp_path) -> None:
    assert _innovus_lines(tmp_path) == [f"read_io_file {TEMPLATE} -no_die_size_adjust"] + RING


def test_the_ring_hook_builds_the_ring_of_the_io_file_of_the_project(tmp_path) -> None:
    lines = _innovus_lines(tmp_path, io_file="/work/ring.io")
    assert lines == ["read_io_file /work/ring.io -no_die_size_adjust"] + RING


def test_the_template_has_its_own_fillers_beside_the_low_voltage_clamps_of_two_sides() -> None:
    template = TEMPLATE.read_text()
    assert template.count("(") == template.count(")")
    sides = re.findall(r"^    \((\w+)\n(.*?)^    \)$", template, re.S | re.M)
    fillers = {side: re.findall(r'name = "IO_FILLER_(\w+)" orientation = (\w+) offset = (\d+) cell = "(\w+)"', body)
               for side, body in sides}
    bus = "sky130_ef_io__com_bus_slice_20um"
    assert {side: found for side, found in fillers.items() if found} == {
        "right": [("MANUAL_E_1", "R270", "4593", bus), ("MANUAL_E_2", "R270", "2354", bus)],
        "left": [("MANUAL_W_1", "R90", "415", bus), ("MANUAL_W_2", "R90", "2279", bus),
                 ("MANUAL_W_3", "R90", "4635", bus)],
    }
