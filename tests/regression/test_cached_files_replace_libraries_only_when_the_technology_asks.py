import json
import sys
from pathlib import Path
from typing import Callable, Dict, Iterator

import pytest

from hammer.config import HammerJSONEncoder
from hammer.technology.sky130 import SKY130Tech
from hammer.vlsi import HammerDriver

PLUGIN = """import os

from hammer.tech import HammerTechnology


class Tech(HammerTechnology):
    {attribute}

    def post_install_script(self) -> None:
        for name in ("std.lef", "std.cdl", "rules.drc", "rules.lvs"):
            with open(os.path.join(self.cache_dir, name), "w") as f:
                f.write("a copy for one tool")


tech = Tech()
"""
Load = Callable[..., Dict[str, str]]


@pytest.fixture
def load(tmp_path: Path, monkeypatch) -> Iterator[Load]:
    """Load a technology whose plugin leaves files in its cache folder and return the files it hands to the tools."""
    def _load(attribute: str = "", **settings) -> Dict[str, str]:
        plugin = tmp_path / "cachetech"
        plugin.mkdir()
        (plugin / "__init__.py").write_text(PLUGIN.format(attribute=attribute))
        (plugin / "defaults.yml").write_text("vlsi.core.node: 28\n")
        (plugin / "cachetech.tech.json").write_text(json.dumps({
            "name": "cachetech",
            "installs": [],
            "libraries": [{"lef_file": "/pdk/std.lef", "spice_file": "/pdk/std.spice", "gds_file": "/pdk/std.gds"}],
            "drc_decks": [{"tool_name": "magic", "deck_name": "drc", "path": "/pdk/rules.drc"}],
            "lvs_decks": [{"tool_name": "netgen", "deck_name": "lvs", "path": "/pdk/rules.lvs"}],
        }))
        monkeypatch.syspath_prepend(str(tmp_path))
        (tmp_path / "project.json").write_text(json.dumps({
            "vlsi.core.technology": "cachetech",
            **{f"vlsi.technology.{key}": value for key, value in settings.items()},
        }, cls=HammerJSONEncoder))
        driver = HammerDriver(HammerDriver.get_default_driver_options()._replace(
            project_configs=[str(tmp_path / "project.json")], obj_dir=str(tmp_path / "obj"),
            log_file=str(tmp_path / "log.txt")))
        driver.load_technology()
        assert driver.tech is not None
        config = driver.tech.config
        assert config.libraries and config.drc_decks and config.lvs_decks
        lib = config.libraries[0]
        files = {"lef": lib.lef_file, "spice": lib.spice_file, "gds": lib.gds_file,
                 "drc": config.drc_decks[0].path, "lvs": config.lvs_decks[0].path}
        return {kind: str(path).replace(driver.tech.cache_dir, "<cache>") for kind, path in files.items()}
    yield _load
    sys.modules.pop("cachetech", None)


def test_files_in_the_cache_folder_do_not_replace_libraries_or_decks(load: Load) -> None:
    assert load() == {"lef": "/pdk/std.lef", "spice": "/pdk/std.spice", "gds": "/pdk/std.gds",
                      "drc": "/pdk/rules.drc", "lvs": "/pdk/rules.lvs"}


def test_files_in_the_cache_folder_replace_them_when_the_plugin_asks(load: Load) -> None:
    assert load("override_with_cached_files = True") == {
        "lef": "<cache>/std.lef", "spice": "<cache>/std.cdl", "gds": "/pdk/std.gds",
        "drc": "<cache>/rules.drc", "lvs": "<cache>/rules.lvs"}


def test_sky130_asks_for_its_repaired_files() -> None:
    assert SKY130Tech.override_with_cached_files


@pytest.mark.parametrize("attribute", ["", "override_with_cached_files = True"])
def test_override_libraries_replaces_files_of_every_technology(load: Load, attribute) -> None:
    files = load(attribute, manually_override_pdk_collateral=True, override_libraries=[
        {"library": {"lef_file": "/mine/std.lef"}}, {"library": {"gds_file": ["/mine/new.gds", "std.gds"]}}])
    assert (files["lef"], files["gds"]) == ("/mine/std.lef", "/mine/new.gds")


def test_override_libraries_needs_the_switch(load: Load) -> None:
    assert load(override_libraries=[{"library": {"lef_file": "/mine/std.lef"}}])["lef"] == "/pdk/std.lef"


def test_loading_a_technology_names_no_missing_override_setting(load: Load, capsys) -> None:
    load()
    out = capsys.readouterr().out
    assert "vlsi.technology.manually_override_pdk_collateral" not in out
    assert "vlsi.technology.override_libraries" not in out


@pytest.mark.parametrize("key", ["manually_override_pdk_collateral", "override_libraries"])
def test_a_value_of_the_wrong_type_is_an_error(load: Load, key) -> None:
    with pytest.raises(TypeError, match="Expected primary type .* for vlsi.technology." + key):
        load(**{key: "/mine/std.lef"})


@pytest.mark.parametrize("switch", [False, True])
def test_no_override_libraries_can_be_written_as_null(load: Load, switch) -> None:
    files = load(manually_override_pdk_collateral=switch, override_libraries=None)
    assert files["lef"] == "/pdk/std.lef"
