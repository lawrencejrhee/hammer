import json
import sys
from pathlib import Path

import pytest

import hammer.par.innovus
from hammer.config import HammerJSONEncoder
from hammer.par.innovus import Innovus
from hammer.vlsi import HammerDriver

PLUGIN = """from hammer.par.innovus import Innovus


class SiteInnovus(Innovus):
    pass


tool = SiteInnovus
"""


@pytest.mark.parametrize("version", ["231", "251"])
def test_an_innovus_plugin_whose_defaults_lack_use_python_writes_tcl(tmp_path: Path, monkeypatch, version) -> None:
    plugin = tmp_path / "siteinnovus"
    plugin.mkdir()
    (plugin / "__init__.py").write_text(PLUGIN)
    folder = Path(hammer.par.innovus.__file__).parent
    defaults = [line for line in (folder / "defaults.yml").read_text().splitlines() if "use_python" not in line]
    (plugin / "defaults.yml").write_text("\n".join(defaults) + "\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    (tmp_path / "top.v").write_text("module top; endmodule\n")
    (tmp_path / "project.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.par_tool": "siteinnovus",
        "par.inputs.top_module": "top",
        "par.inputs.input_files": [str(tmp_path / "top.v")],
        "par.innovus.version": version,
    }, cls=HammerJSONEncoder))
    driver = HammerDriver(HammerDriver.get_default_driver_options()._replace(
        project_configs=[str(tmp_path / "project.json")], obj_dir=str(tmp_path / "obj"),
        log_file=str(tmp_path / "log.txt")))
    try:
        assert driver.load_par_tool()
    finally:
        sys.modules.pop("siteinnovus", None)
    tool = driver.par_tool
    assert isinstance(tool, Innovus)
    tool.append("route_design")
    assert tool.output == ["route_design"]
