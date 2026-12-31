import json
import re

import pytest

from hammer.par.innovus import Innovus
from hammer.vlsi import HammerDriver, HammerDriverOptions
from tests.utils import sky130_scl_project as scl

# Innovus' own values: the opposite leaves holes between cells, or cells without power next to a macro
DEFAULTS = {"place_detail_use_check_drc": "false", "place_detail_check_route": "false", "add_fillers_with_drc": "true"}


@pytest.mark.parametrize("version", ["211", "231", "251"])
def test_innovus_may_put_a_cell_next_to_every_other_cell(tmp_path, version) -> None:
    work = scl.project(tmp_path)
    scl.write(work / "par.json", json.dumps({
        "vlsi.core.par_tool": "hammer.par.innovus",
        "par.innovus.version": version,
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
    settings = dict(re.findall(r"^\s*set_db (\S+) +(.*?)\s*$", "\n".join(tool.output), re.M))
    assert settings["place_detail_check_cut_spacing"] == "true"
    assert {name: settings.get(name, value) for name, value in DEFAULTS.items()} == DEFAULTS
