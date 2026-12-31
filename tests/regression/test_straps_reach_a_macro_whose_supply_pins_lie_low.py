import ast
import json

import pytest

from hammer.par.innovus import Innovus
from hammer.vlsi import HammerDriver, HammerDriverOptions
from tests.utils import sky130_scl_project as scl

PINS = "[get_db insts %s] .base_cell.pg_base_pins.physical_pins.layer_shapes.layer"
LAYERS = f"""set pg_pin_layers [get_db {PINS} -if {{.type == routing}}]
set pg_pin_top [lindex [lsort -integer [get_db $pg_pin_layers .route_index]] end]
set pg_blockage_layers [lmap layer {{li1 met1 met2 met3}} {{
    if {{$pg_pin_top ne {{}} && [get_db [get_db layers $layer] .route_index] > $pg_pin_top}} continue
    set layer
}}]"""


def _floorplan(tmp_path, top_layer=None, kind="hardmacro", python=False, path="ram", **settings):
    work = scl.project(tmp_path)
    ram = {"path": f"chip_top/{path}", "type": kind, "x": 10, "y": 10, "width": 5, "height": 5, "master": "ram"}
    scl.write(work / "par.json", json.dumps({
        "vlsi.core.par_tool": "hammer.par.innovus",
        "par.innovus.version": "251",
        "par.inputs": {"input_files": ["chip_top.mapped.v"], "top_module": "chip_top"},
        "vlsi.inputs.placement_constraints": [
            {"path": "chip_top", "type": "toplevel", "x": 0, "y": 0, "width": 100, "height": 100,
             "margins": {"left": 0, "right": 0, "top": 0, "bottom": 0}},
            {**ram, **({"top_layer": top_layer} if top_layer else {})}],
        **settings,
    }))
    driver = HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(work / "design.yml"), str(work / "par.json")],
        log_file=str(work / "log.txt"), obj_dir=str(work / "build")))
    assert driver.load_par_tool()
    tool = driver.par_tool
    assert isinstance(tool, Innovus)
    return "\n".join(tool.generate_floorplan_py() if python else tool.generate_floorplan_tcl())


@pytest.mark.parametrize("kind", ["hardmacro", "hierarchical"])
def test_straps_above_the_supply_pins_may_cross_the_macro(tmp_path, kind) -> None:
    text = _floorplan(tmp_path, kind=kind)
    blockage = "create_route_blockage -pg_nets -layers $pg_blockage_layers -polygon $pg_blockage_shape"
    assert f"{LAYERS % 'ram'}\n{blockage}" in text
    assert text.count("create_route_blockage") == 1


@pytest.mark.parametrize("path", ["ram", "mem/bank[0].ram"])
def test_the_same_holds_for_the_python_script(tmp_path, path) -> None:
    lines = _floorplan(tmp_path, python=True, path=path).splitlines()
    layers, = [line for line in lines if line.startswith("_pg_blockage_layers = ")]
    assert ast.literal_eval(layers[layers.index("(") + 1:layers.rindex(").split()")]) == LAYERS % f"{{{path}}}"
    blockage = "create_route_blockage(pg_nets=True, layers=_pg_blockage_layers, polygon=_pg_blockage_shape)"
    assert lines.index(blockage) > lines.index(layers)


def test_a_top_layer_that_the_project_names_stays_as_it_is(tmp_path) -> None:
    text = _floorplan(tmp_path, "met4")
    assert "create_route_blockage -pg_nets -layers {li1 met1 met2 met3} -polygon $pg_blockage_shape" in text
    assert "pg_pin_top" not in text


def test_a_top_layer_of_the_python_script_stays_as_it_is(tmp_path) -> None:
    text = _floorplan(tmp_path, "met3", python=True)
    assert "layers=['li1', 'met1', 'met2'], polygon=_pg_blockage_shape)" in text and "pg_pin_top" not in text


def test_without_a_top_layer_straps_are_not_blocked(tmp_path) -> None:
    assert "create_route_blockage" not in _floorplan(tmp_path, **{"par.blockage_spacing_top_layer": None})
