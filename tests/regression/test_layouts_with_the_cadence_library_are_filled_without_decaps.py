import json

import pytest

from hammer.tech.specialcells import CellType
from hammer.vlsi import HammerDriver, HammerDriverOptions
from tests.utils import sky130_open_pdk as open_pdk
from tests.utils import sky130_scl_project as scl


@pytest.mark.parametrize("tool, named", [("innovus", 'set_db add_fillers_cells "{}"'), ("openroad", "{}")])
def test_only_plain_fillers_are_placed(tmp_path, monkeypatch, tool, named) -> None:
    work = scl.project(tmp_path)
    scl.isolate(monkeypatch, work)
    scl.write(work / "par.json", json.dumps({
        "vlsi.core.par_tool": f"hammer.par.{tool}",
        "par.inputs": {"input_files": ["chip_top.mapped.v"], "top_module": "chip_top"},
    }))
    driver = HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(work / "design.yml"), str(work / "par.json")],
        log_file=str(work / "log.txt"), obj_dir=str(work / "build")))
    assert driver.load_par_tool()
    before = len(driver.par_tool.output)
    assert driver.par_tool.add_fillers()
    script = "\n".join(driver.par_tool.output[before:])
    assert named.format("FILL1 FILL2 FILL4 FILL8 FILL16 FILL32 FILL64") in script
    assert "DECAP" not in script


def test_the_open_library_keeps_its_decaps(tmp_path, monkeypatch) -> None:
    work = scl.project(tmp_path)
    scl.isolate(monkeypatch, work)
    open_pdk.add_open_libraries(tmp_path / "pdk")
    tech = open_pdk.load(work, {"technology.sky130.stdcell_library": "sky130_fd_sc_hd"}).tech
    [decaps] = tech.get_special_cell_by_type(CellType.Decap)
    assert all(name.startswith("sky130_fd_sc_hd__decap_") for name in decaps.name)
