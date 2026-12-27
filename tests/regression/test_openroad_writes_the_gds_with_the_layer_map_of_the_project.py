import json
import re
from typing import Any, Optional, Tuple

import pytest

from hammer.logging import HammerVLSILogging, Level
from hammer.par.openroad import OpenROADPlaceAndRoute
from hammer.vlsi import HammerDriver, HammerDriverOptions


def _layer_map(tmp_path, tech_map: Optional[str], **settings: Any) -> Tuple[str, bool]:
    """The layer map that OpenROAD par hands to KLayout, and whether it warns that there is none."""
    techfile = tmp_path / "klayout.lyt"
    techfile.write_text("<technology>\n <lefdef>\n </lefdef>\n</technology>\n")
    (tmp_path / "config.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.par_tool": "hammer.par.openroad",
        "vlsi.inputs.hierarchical.config_source": "none",
        "vlsi.technology.extra_macro_sizes": [],
        "par.inputs.input_files": ["top.v"],
        "par.inputs.top_module": "top",
        "par.openroad.klayout_techfile_source": str(techfile),
        **{f"par.inputs.{key}": value for key, value in settings.items()},
    }))
    driver = HammerDriver(HammerDriverOptions(environment_configs=[], project_configs=[str(tmp_path / "config.json")],
                                              log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "obj")))
    driver.tech.config.gds_map_file = tech_map
    assert driver.load_par_tool(run_dir=str(tmp_path / "par-rundir"))
    tool = driver.par_tool
    assert isinstance(tool, OpenROADPlaceAndRoute)
    said = []
    HammerVLSILogging.add_callback(said.append)
    found = re.search(r"-rd layer_map=(.*) \\$", tool.write_gds(), re.M)
    assert found
    advice = "Set par.inputs.gds_map_file to choose them yourself."
    return found.group(1), any(message.level is Level.WARNING and advice in message.message for message in said)


@pytest.mark.parametrize("mode", ["auto", "manual", "empty"])
@pytest.mark.parametrize("tech_map", ["/pdk/tech.map", None])
def test_the_map_of_the_project_is_used_in_every_mode(tmp_path, mode, tech_map) -> None:
    assert _layer_map(tmp_path, tech_map, gds_map_mode=mode, gds_map_file="/work/my.map") == ("/work/my.map", False)


def test_the_map_of_the_technology_is_used_when_the_project_names_none(tmp_path) -> None:
    assert _layer_map(tmp_path, "/pdk/tech.map") == ("/pdk/tech.map", False)


@pytest.mark.parametrize("tech_map, settings", [
    (None, {}),
    ("/pdk/tech.map", {"gds_map_mode": "empty"}),
    ("/pdk/tech.map", {"gds_map_file": ""}),
])
def test_without_a_map_par_warns_and_leaves_the_layers_to_klayout(tmp_path, tech_map, settings) -> None:
    assert _layer_map(tmp_path, tech_map, **settings) == ("", True)
