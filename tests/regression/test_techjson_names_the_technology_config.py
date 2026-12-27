import json
import sys
from pathlib import Path

from hammer.config import HammerJSONEncoder
from hammer.vlsi import HammerDriver

PLUGIN = """from hammer.tech import HammerTechnology, TechJSON


class Tech(HammerTechnology):
    def post_install_script(self) -> None:
        assert isinstance(self.config, TechJSON)
        self.config = TechJSON(name=self.config.name, libraries=[], dont_use_list=["XX*"])


tech = Tech()
"""


def test_a_technology_plugin_can_import_techjson(tmp_path: Path, monkeypatch) -> None:
    plugin = tmp_path / "techjsontech"
    plugin.mkdir()
    (plugin / "__init__.py").write_text(PLUGIN)
    (plugin / "defaults.yml").write_text("vlsi.core.node: 28\n")
    config = {"name": "techjsontech", "installs": [], "libraries": []}
    (plugin / "techjsontech.tech.json").write_text(json.dumps(config))
    monkeypatch.syspath_prepend(str(tmp_path))
    (tmp_path / "project.json").write_text(json.dumps({"vlsi.core.technology": "techjsontech"}, cls=HammerJSONEncoder))
    driver = HammerDriver(HammerDriver.get_default_driver_options()._replace(
        project_configs=[str(tmp_path / "project.json")], obj_dir=str(tmp_path / "obj"),
        log_file=str(tmp_path / "log.txt")))
    try:
        driver.load_technology()
    finally:
        sys.modules.pop("techjsontech", None)
    assert driver.tech is not None and driver.tech.config.dont_use_list == ["XX*"]
