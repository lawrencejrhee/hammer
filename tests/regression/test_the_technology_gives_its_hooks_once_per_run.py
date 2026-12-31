import json
import sys
import types

import pytest

from hammer.tech import HammerTechnology
from hammer.vlsi import HammerDriver, HammerDriverOptions, fingerprints, rtl_check
from hammer.vlsi.cli_driver import CLIDriver

TECH = '''import json
import os

from hammer.tech import HammerTechnology
from hammer.vlsi import HammerTool


def note(x: HammerTool) -> bool:
    with open(os.path.join(x.run_dir, "note.txt"), "a") as f:
        f.write("steps %s\\n" % x.get_setting("my.steps"))
    return True


class HookTech(HammerTechnology):
    hooks = []
    asked = []

    def get_tech_syn_hooks(self, tool_name):
        self.asked.append(tool_name)
        if self.get_setting("synthesis.oldsynth.version") >= "201":
            self.hooks.append(HammerTool.make_pre_insertion_hook("step1", note))
        self.set_setting("my.steps", len(self.hooks))
        return self.hooks

    def get_tech_par_hooks(self, tool_name):
        self.asked.append(tool_name)
        return []

    get_tech_drc_hooks = get_tech_lvs_hooks = get_tech_par_hooks


tech = HookTech()
'''

TOOL = '''from hammer.synthesis.mocksynth import MockSynth


class OldSynth(MockSynth):
    pass


tool = OldSynth
'''


DEFAULTS = '''synthesis.oldsynth.version: "211"
synthesis.mocksynth:
  step1: "a"
  step2: "b"
  step2_succeeds: true
  step3: "c"
  step4: "d"
'''


def _digest(paths, include_dirs=(), defines=(), top_module=None):
    return "0" * 64, []


@pytest.fixture
def flow(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(rtl_check, "digest_units", _digest)
    monkeypatch.setattr(rtl_check, "digest_files", _digest)
    for name in ("HAMMER_PD_CACHE", "HAMMER_AIRFLOW_DESIGN", "HAMMER_SUBSTEP_RESUME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "0")
    monkeypatch.syspath_prepend(str(tmp_path / "plugins"))
    for name, text in (("hook_tech", TECH), ("oldsynth", TOOL)):
        package = tmp_path / "plugins" / name
        package.mkdir(parents=True)
        (package / "__init__.py").write_text(text)
    (tmp_path / "plugins" / "hook_tech" / "hook_tech.tech.json").write_text(json.dumps(
        {"name": "hook_tech", "grid_unit": "0.001", "time_unit": "1 ns", "installs": [], "libraries": []}))
    (tmp_path / "plugins" / "oldsynth" / "defaults.yml").write_text(DEFAULTS)
    (tmp_path / "top.v").write_text("module dummy(input a, output b); assign b = a; endmodule\n")
    (tmp_path / "mock").mkdir()
    yield Flow(tmp_path, capsys)
    for name in ("hook_tech", "oldsynth"):
        sys.modules.pop(name, None)


class Flow:
    def __init__(self, tmp_path, capsys) -> None:
        self.tmp, self.capsys = tmp_path, capsys

    def config(self, **settings) -> str:
        path = self.tmp / "config.json"
        path.write_text(json.dumps(dict({
            "vlsi.core.technology": "hook_tech",
            "vlsi.core.synthesis_tool": "oldsynth",
            "vlsi.core.par_tool": "hammer.par.nop",
            "vlsi.inputs.hierarchical.config_source": "none",
            "vlsi.technology.extra_macro_sizes": [],
            "synthesis.inputs.top_module": "dummy",
            "synthesis.inputs.input_files": [str(self.tmp / "top.v")],
            "synthesis.mocksynth.temp_folder": str(self.tmp / "mock"),
        }, **settings)))
        return str(path)

    def new_process(self) -> None:
        if "hook_tech" in sys.modules:
            sys.modules["hook_tech"].HookTech.hooks.clear()
            sys.modules["hook_tech"].HookTech.asked.clear()

    def run(self, action, **settings):
        self.new_process()
        self.capsys.readouterr()
        with pytest.raises(SystemExit) as cm:
            CLIDriver().main(args=[action, "-p", self.config(**settings), "-o", str(self.tmp / "out.json"), "--obj_dir",
                                   str(self.tmp / "obj"), "--log", str(self.tmp / "log.txt")])
        return cm.value.code, self.capsys.readouterr().out

    def syn(self, **settings) -> str:
        code, out = self.run("syn", **settings)
        assert code == 0, out
        assert sys.modules["hook_tech"].HookTech.asked == ["oldsynth"]
        return out

    def notes(self) -> list:
        return (self.tmp / "obj" / "syn-rundir" / "note.txt").read_text().splitlines()


def test_a_getter_that_reads_the_tool_version_and_fills_its_own_list_works(flow) -> None:
    flow.syn()
    assert flow.notes() == ["steps 1"]
    assert "can skip syn" in flow.syn()
    assert flow.notes() == ["steps 1"]


def test_an_older_tool_version_gives_other_hooks_and_a_new_run(flow) -> None:
    flow.syn()
    out = flow.syn(**{"synthesis.oldsynth.version": "191"})
    assert "can skip syn" not in out and "synthesis.hooks_fingerprint_sha256" in out
    assert flow.notes() == ["steps 1"]


@pytest.mark.parametrize("action,inputs", [
    ("par", {"input_files": ["top.v"]}), ("drc", {"layout_file": "top.v"}),
    ("lvs", {"layout_file": "top.v", "schematic_files": ["top.v"]})])
def test_every_later_stage_asks_once_too(flow, monkeypatch, action, inputs) -> None:
    monkeypatch.chdir(flow.tmp)
    settings = {f"{action}.inputs.{name}": value for name, value in dict(inputs, top_module="dummy").items()}
    code, out = flow.run(action, **{f"vlsi.core.{action}_tool": f"hammer.{action}.nop"}, **settings)
    assert code == 0, out
    assert sys.modules["hook_tech"].HookTech.asked == ["nop"]


def test_a_tool_that_does_not_exist_is_named_as_the_reason(flow) -> None:
    code, out = flow.run("par", **{"vlsi.core.par_tool": "nosuchpar"})
    assert code != 0
    assert "par.tool_fingerprint_sha256 (nosuchpar): ModuleNotFoundError" in out


def test_a_tool_that_does_not_load_is_the_reason_when_the_getter_needs_its_settings(flow) -> None:
    (flow.tmp / "plugins" / "oldsynth" / "__init__.py").write_text("import not_there\n")
    code, out = flow.run("syn")
    assert code != 0
    assert "(oldsynth): ModuleNotFoundError: No module named 'not_there'" in out


def test_the_question_leaves_the_settings_as_they_were(flow) -> None:
    driver = HammerDriver(HammerDriverOptions(environment_configs=[], project_configs=[flow.config()],
                                              log_file=str(flow.tmp / "log.txt"), obj_dir=str(flow.tmp / "obj")))
    flow.new_process()
    before = driver.database.get_database_json()
    fingerprints.stage_fingerprints(driver, None, "syn")
    after = json.loads(driver.database.get_database_json())
    assert after.pop("my.steps") == 1
    assert after == json.loads(before)
    assert not driver.database.has_setting("synthesis.oldsynth.version")
    first = fingerprints.tech_hooks(driver, "get_tech_syn_hooks", "oldsynth")
    assert [action.step.name for action in first] == ["note"]
    assert fingerprints.tech_hooks(driver, "get_tech_syn_hooks", "oldsynth") == first
    assert sys.modules["hook_tech"].HookTech.asked == ["oldsynth"]


def test_a_run_without_fingerprints_asks_the_technology_itself() -> None:
    asked = []

    class Tech(HammerTechnology):
        def get_tech_drc_hooks(self, tool_name):
            asked.append(tool_name)
            return ["hook"]

    driver = types.SimpleNamespace(tech=Tech())
    assert fingerprints.tech_hooks(driver, "get_tech_drc_hooks", "nop") == ["hook"]
    assert fingerprints.tech_hooks(driver, "get_tech_drc_hooks", "nop") == ["hook"]
    assert asked == ["nop", "nop"]
