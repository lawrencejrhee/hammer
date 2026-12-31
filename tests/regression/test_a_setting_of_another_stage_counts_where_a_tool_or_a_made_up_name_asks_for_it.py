import shutil
from pathlib import Path

import pytest

import hammer.synthesis.mocksynth
from hammer.vlsi import code_fingerprints
from tests.regression.test_a_setting_of_another_stage_counts_where_a_hook_names_it import Project, project

HOOKS = '''import os

from hammer.vlsi import CLIDriver, HammerTool

OTHER = "drc"
NAMES = ["my_width", "my_depth"]


def ask(x, name):
    return x.get_setting(OTHER + "." + name)


def syn_note(x: HammerTool) -> bool:
    with open(os.path.join(x.run_dir, "note.txt"), "w") as f:
        f.write(str(%s))
    return True


class ProjectDriver(CLIDriver):
    def get_extra_synthesis_hooks(self):
        return [HammerTool.make_pre_insertion_hook("step1", syn_note)]
'''

TOOL = '''import os

import outside_helper
from hammer.synthesis.mocksynth import MockSynth


class OutsideSynth(MockSynth):
    def fill_outputs(self) -> bool:
        with open(os.path.join(self.run_dir, "note.txt"), "w") as f:
            f.write(str(outside_helper.width(self)) + str(self.get_setting("lvs.my_file")))
        return super().fill_outputs()


tool = OutsideSynth
'''


@pytest.mark.parametrize("asked", [
    'x.get_setting("drc" + ".my_width")',
    'x.get_setting(f"{OTHER}.my_width")',
    'x.get_setting("%s.my_width" % OTHER)',
    'x.get_setting("{}.my_width".format(OTHER))',
    'x.get_setting(".".join(["drc", "my_width"]))',
    'x.get_setting(nullvalue=0, key="drc." + "my_width")',
    '[x.get_setting("drc." + name, 0) for name in NAMES if name != "my_depth"]',
    'x.get_setting_suffix("drc.my", "width")',
    'ask(x, "my_width")',
    'made_up_names.width(x)',
])
def test_a_hook_counts_a_setting_whose_name_it_puts_together(project, monkeypatch, asked) -> None:
    (project.driver_file.parent / "made_up_names.py").write_text(
        'def width(x):\n    return x.get_setting("drc.%s_width" % "my")\n')
    monkeypatch.syspath_prepend(str(project.driver_file.parent))
    project.driver_file.write_text(("import made_up_names\n" if "made_up" in asked else "") + HOOKS % asked)
    project.syn()
    assert "4" in project.note()
    assert "can skip syn" in project.syn()
    out = project.syn(**{"drc.my_width": 6})
    assert "can skip syn" not in out and "synthesis.hooks_fingerprint_sha256" in out
    assert "6" in project.note()
    assert "can skip syn" in project.syn(**{"drc.my_width": 6, "lvs.my_file": "x", "par.my_own": 2})


@pytest.fixture
def outside(project, monkeypatch):
    plugins = project.tmp / "plugins"
    (plugins / "outside_synth").mkdir(parents=True)
    (plugins / "outside_synth" / "__init__.py").write_text(TOOL)
    defaults = Path(hammer.synthesis.mocksynth.__file__).parent / "defaults.yml"
    (plugins / "outside_synth" / "defaults.yml").write_text(defaults.read_text())
    (plugins / "outside_helper.py").write_text('def width(x):\n    return x.get_setting("drc.my_" + "width")\n')
    monkeypatch.syspath_prepend(str(plugins))
    project.settings["vlsi.core.synthesis_tool"] = "outside_synth"
    project.driver_file.write_text("from hammer.vlsi import CLIDriver as ProjectDriver\n")
    return project


@pytest.mark.parametrize("key, value", [("drc.my_width", 6), ("lvs.my_file", "another")])
def test_a_tool_plugin_of_the_project_counts_the_settings_of_other_stages_that_it_names(outside, key, value) -> None:
    outside.syn()
    assert outside.note() == "4" + str(outside.deck)
    assert "can skip syn" in outside.syn()
    out = outside.syn(**{key: value})
    assert "can skip syn" not in out and "synthesis.collateral_fingerprint_sha256" in out
    assert str(value) in outside.note()
    assert "can skip syn" in outside.syn(**{key: value, "power.my_load": 7, "par.my_own": 7})


def test_the_file_that_such_a_setting_names_counts(outside) -> None:
    outside.syn()
    outside.deck.write_text("rule 2, longer\n")
    assert "can skip syn" not in outside.syn()
    assert "can skip syn" in outside.syn()


def test_a_result_of_a_later_stage_does_not_count_where_the_tool_lists_it(outside) -> None:
    result = outside.tmp / "obj" / "par-rundir" / "top.gds"
    outside.settings.update({"drc.my_width": str(result), "lvs.my_file": [str(result)]})
    outside.syn()
    result.parent.mkdir()
    result.write_text("layout 1\n")
    assert "can skip syn" in outside.syn()
    result.write_text("layout 2, longer\n")
    assert "can skip syn" in outside.syn()


BOTH = '''import os

from hammer.par.mockpar import MockPlaceAndRoute
from hammer.synthesis.mocksynth import MockSynth
from {lib} import width as how_wide

__all__ = ["OutsidePar", "OutsideSynth"]
ORDER = "par"
ORDER += ".my_own"
OPTIONS = []
for name in ("sim.my_option",):
    OPTIONS.append(name)


class ParOptions:
    FILE = "lvs.my_file"

    def options(self):
        name = self.name
        return name, ORDER, how_wide(self), self.get_setting("power.my_load"), OutsideSynth


class OutsidePar(ParOptions, MockPlaceAndRoute):
    def fill_outputs(self) -> bool:
        return bool(self.options()) and super().fill_outputs()


class OutsideSynth(MockSynth):
    def fill_outputs(self) -> bool:
        with open(os.path.join(self.run_dir, "note.txt"), "w") as f:
            f.write(str({asked}))
        return super().fill_outputs()
'''
OF_PAR = {".my_own", "drc.my_width", "lvs.my_file", "power.my_load"}


@pytest.mark.parametrize("asked, counted", [
    ("self.get_setting('power.my_load')", {"power.my_load"}),
    ("ORDER", {".my_own"}),
    ("how_wide(self)", {"drc.my_width"}),
    ("ParOptions.FILE", OF_PAR),
    ("eval('Par' + 'Options').FILE", OF_PAR),
], ids=["own", "constant", "function", "class", "computed"])
def test_a_tool_does_not_count_what_only_another_tool_in_its_file_uses(tmp_path, monkeypatch, request, asked,
                                                                       counted) -> None:
    name = "both_tools_" + request.node.callspec.id
    (tmp_path / f"{name}.py").write_text(f"from {name}_file import OutsideSynth as tool\n")
    (tmp_path / f"{name}_file.py").write_text(BOTH.format(lib=name + "_lib", asked=asked))
    (tmp_path / f"{name}_lib.py").write_text('def width(x):\n    return x.get_setting("drc.my_width")\n')
    monkeypatch.syspath_prepend(str(tmp_path))
    names = code_fingerprints.names_in_tool(name, {})
    assert names & OF_PAR == counted and "sim.my_option" in names


def test_a_changed_setting_of_another_tool_in_the_same_file_leaves_a_stage_alone(outside) -> None:
    package = outside.tmp / "plugins" / "both_tools_synth"
    shutil.copytree(package.parent / "outside_synth", package)
    asked = "self.get_setting('lvs.my_file')"
    (package / "__init__.py").write_text(BOTH.format(lib="outside_helper", asked=asked) + "\n\ntool = OutsideSynth\n")
    outside.settings["vlsi.core.synthesis_tool"] = "both_tools_synth"
    outside.syn()
    assert outside.note() == str(outside.deck)
    changed = {"drc.my_width": 6, "par.my_own": 7, "power.my_load": 8}
    assert "can skip syn" in outside.syn(**changed)
    assert "can skip syn" not in outside.syn(**changed, **{"lvs.my_file": "another"})


def test_a_file_that_another_tool_in_the_same_file_reads_leaves_a_stage_alone(outside) -> None:
    package = outside.tmp / "plugins" / "two_tools_synth"
    shutil.copytree(package.parent / "outside_synth", package)
    files = [outside.tmp / f"{name}_plan.txt" for name in ("syn", "par")]
    text = BOTH.format(lib="outside_helper", asked=f"open('{files[0]}').read()")
    (package / "__init__.py").write_text(text.replace("bool(self.options())", f"bool(open('{files[1]}').read())")
                                         + "\n\ntool = OutsideSynth\n")
    outside.settings["vlsi.core.synthesis_tool"] = "two_tools_synth"
    for path in files:
        path.write_text("one\n")
    outside.syn()
    assert outside.note() == "one\n" and "can skip syn" in outside.syn()
    files[1].write_text("two\n")
    assert "can skip syn" in outside.syn()
    files[0].write_text("two\n")
    assert "can skip syn" not in outside.syn()
    assert outside.note() == "two\n" and "can skip syn" in outside.syn()


def test_of_the_installed_packages_only_that_of_the_tool_counts(tmp_path, monkeypatch) -> None:
    for name, text in {
        "installed_synth/__init__.py": "from hammer.synthesis.mocksynth import MockSynth\n\nimport big_library\n"
                                       "from installed_synth import names\n\ntool = MockSynth\n",
        "installed_synth/names.py": 'WIDTH = "drc.my_width"\n',
        "big_library.py": 'FILE = "lvs.my_file"\n',
    }.items():
        path = tmp_path / "site-packages" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    monkeypatch.syspath_prepend(str(tmp_path / "site-packages"))
    names = code_fingerprints.names_in_tool("installed_synth", {})
    assert "drc.my_width" in names and "lvs.my_file" not in names


def test_the_tools_of_the_hammer_package_do_not_count_more(project) -> None:
    for name in ("hammer.synthesis.mocksynth", "hammer.synthesis.genus", "hammer.par.innovus", "hammer.lvs.pegasus"):
        assert code_fingerprints.names_in_tool(name, {}) == set(), name
