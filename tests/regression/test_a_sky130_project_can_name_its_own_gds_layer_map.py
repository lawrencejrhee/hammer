import re
from pathlib import Path
from typing import Any

import pytest

import hammer.technology.sky130 as sky130
from hammer.par.innovus import Innovus
from tests.utils import sky130_open_pdk, sky130_scl_project as scl

PDK_MAP = str(Path(sky130.__file__).parent / "sky130_lefpin.map")


def _layer_map(tmp_path: Path, par_tool: str, stdcell_library: str, **settings: Any) -> str:
    """The layer map that par writes the GDS with."""
    work = scl.project(tmp_path)
    pdk = sky130_open_pdk.add_open_libraries(tmp_path / "pdk")
    scl.write(pdk / "libs.tech" / "klayout" / "tech" / "sky130A.lyt", "<technology>\n</technology>\n")
    driver = sky130_open_pdk.load(work, {
        "vlsi.core.par_tool": par_tool,
        "technology.sky130.stdcell_library": stdcell_library,
        "par.inputs": {"input_files": ["chip_top.mapped.v"], "top_module": "chip_top", **settings},
    })
    assert driver.load_par_tool()
    tool = driver.par_tool
    commands = tool.write_gds()
    if isinstance(tool, Innovus):
        commands = "\n".join(tool.output)
    maps = set(re.findall(r"(?:-map_file |-rd layer_map=)(\S+)", commands))
    assert len(maps) == 1
    return maps.pop()


@pytest.mark.parametrize("stdcell_library", ["sky130_fd_sc_hd", "sky130_scl"])
@pytest.mark.parametrize("par_tool", ["hammer.par.innovus", "hammer.par.openroad"])
def test_par_writes_the_gds_with_the_layer_map_that_the_project_names(tmp_path, par_tool, stdcell_library) -> None:
    assert _layer_map(tmp_path, par_tool, stdcell_library, gds_map_file="/work/my.map") == "/work/my.map"


@pytest.mark.parametrize("stdcell_library", ["sky130_fd_sc_hd", "sky130_scl"])
@pytest.mark.parametrize("par_tool", ["hammer.par.innovus", "hammer.par.openroad"])
def test_par_writes_the_gds_with_the_layer_map_of_the_technology_by_default(tmp_path, par_tool,
                                                                            stdcell_library) -> None:
    assert _layer_map(tmp_path, par_tool, stdcell_library) == PDK_MAP


def test_the_automatic_mode_takes_the_layer_map_of_the_technology(tmp_path) -> None:
    assert _layer_map(tmp_path, "hammer.par.innovus", "sky130_fd_sc_hd", gds_map_mode="auto",
                      gds_map_file="/work/my.map") == PDK_MAP
