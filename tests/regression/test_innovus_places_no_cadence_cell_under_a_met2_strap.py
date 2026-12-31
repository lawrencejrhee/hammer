import json
import re

import pytest

from hammer.par.innovus import Innovus
from hammer.vlsi import HammerDriver, HammerDriverOptions
from tests.utils import sky130_open_pdk as open_pdk
from tests.utils import sky130_scl_project as scl


@pytest.mark.parametrize("library, kept_clear", [("sky130_scl", ["met2"]), ("sky130_fd_sc_hd", [])])
def test_only_cells_with_pins_on_met1_keep_clear_of_the_straps(tmp_path, monkeypatch, library, kept_clear) -> None:
    work = scl.project(tmp_path)
    scl.isolate(monkeypatch, work)
    open_pdk.add_open_libraries(tmp_path / "pdk")
    scl.write(work / "par.json", json.dumps({
        "technology.sky130.stdcell_library": library,
        "vlsi.core.par_tool": "hammer.par.innovus",
        "par.inputs": {"input_files": ["chip_top.mapped.v"], "top_module": "chip_top"},
    }))
    driver = HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(work / "design.yml"), str(work / "par.json")],
        log_file=str(work / "log.txt"), obj_dir=str(work / "build")))
    assert driver.load_par_tool()
    tool = driver.par_tool
    assert isinstance(tool, Innovus) and driver.tech is not None
    hooks = {hook.step.name: hook.step.func for hook in driver.tech.get_tech_par_hooks(tool.name)}
    assert hooks["sky130_innovus_settings"](tool)
    numbers = re.findall(r"^\s*set_db place_detail_preroute_as_obs (\d+)\s*$", "\n".join(tool.output), re.M)
    routing = {metal.index: metal.name for metal in tool.get_stackup().metals}
    assert [routing[int(number)] for number in numbers] == kept_clear
