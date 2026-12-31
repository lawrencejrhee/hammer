import json
import re

import pytest

from hammer.par.innovus import Innovus
from hammer.tech.specialcells import CellType, SpecialCell
from hammer.vlsi import HammerDriver, HammerDriverOptions
from tests.utils import sky130_scl_project as scl

AREA = {"x": 0, "y": 0, "width": 50, "height": 50}
# In Tcl and in Python: the command that names the cells, and the commands that place them
NAMED = re.compile(r"^(?:set_db |db\(\)\.)add_fillers_cells(?: = | )['\"](.*)['\"]$")
PLACED = re.compile(r"^(?:add_fillers|add_decaps)\b")


def _filler_step(tmp_path, settings, decaps=True):
    """The names that each command of the filler step works on, the names left at its end, and the technology's."""
    work = scl.project(tmp_path)
    scl.write(work / "par.json", json.dumps({
        "vlsi.core.par_tool": "hammer.par.innovus",
        "par.inputs": {"input_files": ["chip_top.mapped.v"], "top_module": "chip_top"},
        **settings,
    }))
    driver = HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(work / "design.yml"), str(work / "par.json")],
        log_file=str(work / "log.txt"), obj_dir=str(work / "build")))
    assert driver.load_par_tool()
    tool = driver.par_tool
    assert isinstance(tool, Innovus) and driver.tech is not None and driver.tech.config.special_cells is not None
    driver.tech.config.special_cells = [
        cell for cell in driver.tech.config.special_cells if cell.cell_type != CellType.Decap]
    if decaps:
        driver.tech.config.special_cells.append(SpecialCell(cell_type=CellType.Decap, name=["DECAP_4", "DECAP_8"]))
    cells = {kind: [str(name) for cell in driver.tech.get_special_cell_by_type(kind) for name in cell.name]
             for kind in (CellType.Decap, CellType.StdFiller)}
    before = len(tool.output)
    assert tool.add_fillers()
    named, used = [], []
    for line in "\n".join(tool.output[before:]).splitlines():
        match = NAMED.match(line.strip())
        if match:
            named = match.group(1).split()
        elif PLACED.match(line.strip()):
            used.append(named)
    return used, named, cells[CellType.Decap], cells[CellType.StdFiller]


@pytest.mark.parametrize("version", ["211", {"par.innovus.version": "251", "par.innovus.use_python": True}])
@pytest.mark.parametrize("constraint", [
    None, {"target": "density", "density": "0.3"}, {"target": "density", "density": "0.3", **AREA},
    {"target": "capacitance", "capacitance": "50 pF"}, {"target": "capacitance", "capacitance": "50 pF", **AREA},
])
def test_the_step_ends_with_the_names_of_all_cells_but_decaps_of_a_given_amount(tmp_path, version, constraint) -> None:
    settings = dict(version) if isinstance(version, dict) else {"par.innovus.version": version}
    if constraint is not None:
        settings["vlsi.inputs.decaps"] = [constraint]
    used, named, decaps, fillers = _filler_step(tmp_path, settings)
    by_capacitance = constraint is not None and constraint["target"] == "capacitance"
    assert decaps and fillers and used == [[] if by_capacitance else decaps, fillers]
    assert named == (decaps + fillers if constraint is None else fillers)


def test_a_technology_without_decaps_names_its_fillers_once(tmp_path) -> None:
    used, named, decaps, fillers = _filler_step(tmp_path, {"par.innovus.version": "211"}, decaps=False)
    assert not decaps and used == [fillers] and named == fillers
