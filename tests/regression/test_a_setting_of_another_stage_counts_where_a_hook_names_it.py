import importlib.util
import json
import os
import sys
import uuid

import pytest

from hammer.vlsi import HammerDriver, HammerDriverOptions, code_fingerprints, fingerprints, rtl_check

DRIVER = '''import os

from hammer.vlsi import CLIDriver, HammerTool

LOAD = "power.my_load"


def syn_note(x: HammerTool) -> bool:
    with open(os.path.join(x.run_dir, "note.txt"), "w") as f:
        f.write(str(x.get_setting("drc.my_width")))
    return True


def par_note(x: HammerTool) -> bool:
    x.append(str(x.get_setting(LOAD)) + str(x.get_setting("lvs.my_file")) + str(x.get_setting("par.my_own")))
    x.append(str(x.get_setting("drc.submit.command")) + str(x.get_setting("synthesis.outputs.sdc")))
    return True


class ProjectDriver(CLIDriver):
    def get_extra_synthesis_hooks(self):
        return [HammerTool.make_pre_insertion_hook("step1", syn_note)]

    def get_extra_par_hooks(self):
        return [HammerTool.make_persistent_hook(par_note)]
'''

TECH = '''from hammer.tech import HammerTechnology


class WordTech(HammerTechnology):
    limit = "timing.my_unused"


tech = WordTech()
'''


def _digest(paths, include_dirs=(), defines=(), top_module=None):
    return "0" * 64, []


@pytest.fixture
def project(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(rtl_check, "digest_units", _digest)
    monkeypatch.setattr(rtl_check, "digest_files", _digest)
    for name in ("HAMMER_PD_CACHE", "HAMMER_AIRFLOW_DESIGN", "HAMMER_SUBSTEP_RESUME", "HAMMER_PD_COLLAT_DEBUG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "0")
    p = Project(tmp_path, monkeypatch, capsys)
    yield p
    sys.modules.pop(p.module, None)


class Project:
    def __init__(self, tmp_path, monkeypatch, capsys) -> None:
        self.tmp, self.mp, self.capsys = tmp_path, monkeypatch, capsys
        self.module = f"project_driver_{uuid.uuid4().hex[:8]}"
        self.driver_file = tmp_path / "project" / f"{self.module}.py"
        self.driver_file.parent.mkdir()
        self.driver_file.write_text(DRIVER)
        (tmp_path / "mock").mkdir()
        (tmp_path / "top.v").write_text("module dummy(input a, output b); assign b = a; endmodule\n")
        self.deck = tmp_path / "deck.txt"
        self.deck.write_text("rule 1\n")
        self.settings = {"drc.my_width": 4, "power.my_load": 1, "lvs.my_file": str(self.deck), "par.my_own": 1,
                         "drc.submit.command": "local", "timing.my_unused": 1}

    def cli(self):
        spec = importlib.util.spec_from_file_location(self.module, str(self.driver_file))
        mod = importlib.util.module_from_spec(spec)
        self.mp.setitem(sys.modules, self.module, mod)
        spec.loader.exec_module(mod)
        return mod.ProjectDriver()

    def config(self, **changes) -> str:
        path = self.tmp / "config.json"
        path.write_text(json.dumps(dict({
            "vlsi.core.technology": "hammer.technology.nop",
            "vlsi.core.synthesis_tool": "hammer.synthesis.mocksynth",
            "vlsi.core.par_tool": "hammer.par.nop",
            "vlsi.inputs.hierarchical.config_source": "none",
            "vlsi.technology.extra_macro_sizes": [],
            "synthesis.inputs.top_module": "dummy",
            "synthesis.inputs.input_files": [str(self.tmp / "top.v")],
            "synthesis.mocksynth.temp_folder": str(self.tmp / "mock"),
        }, **dict(self.settings, **changes))))
        return str(path)

    def syn(self, **changes) -> str:
        self.capsys.readouterr()
        with pytest.raises(SystemExit) as cm:
            self.cli().main(args=["syn", "-p", self.config(**changes), "-o", str(self.tmp / "out.json"), "--obj_dir",
                                  str(self.tmp / "obj"), "--log", str(self.tmp / "log.txt")])
        out = self.capsys.readouterr().out
        assert cm.value.code == 0, out
        return out

    def note(self) -> str:
        return (self.tmp / "obj" / "syn-rundir" / "note.txt").read_text()

    def hooks(self, stage: str, **changes) -> str:
        """The stage's hooks fingerprint, computed in a fresh driver as each action does."""
        self.mp.setattr(code_fingerprints, "_LITERALS", {})
        driver = HammerDriver(HammerDriverOptions(
            environment_configs=[], project_configs=[self.config(**changes)], log_file=str(self.tmp / "log.txt"),
            obj_dir=str(self.tmp / "obj")))
        cli = self.cli()
        extra = cli.get_extra_par_hooks() if stage == "par" else cli.get_extra_synthesis_hooks()
        keys = fingerprints.stage_fingerprints(driver, cli, stage, extra)
        return keys[f"{fingerprints.FINGERPRINT_STAGES[stage]}.hooks_fingerprint_sha256"]


def test_syn_runs_again_when_the_drc_setting_that_its_hook_reads_changes(project) -> None:
    project.syn()
    assert project.note() == "4"
    assert "can skip syn" in project.syn()
    out = project.syn(**{"drc.my_width": 6})
    assert "can skip syn" not in out and "synthesis.hooks_fingerprint_sha256" in out
    assert project.note() == "6"
    assert "can skip syn" in project.syn(**{"drc.my_width": 6})
    assert "can skip syn" in project.syn(**{"drc.my_width": 6, "timing.my_unused": 2, "power.my_load": 2})


def test_each_hook_counts_the_settings_that_it_names(project) -> None:
    syn, par = project.hooks("syn"), project.hooks("par")
    assert project.hooks("syn") == syn and project.hooks("par") == par
    for key, stages in (("drc.my_width", {"syn"}), ("power.my_load", {"par"}), ("timing.my_unused", set()),
                        ("par.my_own", set())):
        changed = {key: 9}
        assert (project.hooks("syn", **changed) != syn) == ("syn" in stages), key
        assert (project.hooks("par", **changed) != par) == ("par" in stages), key


def test_a_name_that_the_project_does_not_set_adds_nothing(project, monkeypatch) -> None:
    for key in ("drc.my_width", "power.my_load", "lvs.my_file"):
        del project.settings[key]
    syn, par = project.hooks("syn"), project.hooks("par")
    monkeypatch.setattr(code_fingerprints, "_other_stage_lines", lambda *args: [])
    assert (project.hooks("syn"), project.hooks("par")) == (syn, par)


def test_the_file_that_the_setting_names_counts(project) -> None:
    syn, par = project.hooks("syn"), project.hooks("par")
    project.deck.write_text("rule 2, longer\n")
    assert project.hooks("par") != par and project.hooks("syn") == syn


def test_the_rtl_and_the_files_of_the_own_run_folder_do_not_count_again(project) -> None:
    report = project.tmp / "obj" / "par-rundir" / "report.txt"
    report.parent.mkdir(parents=True)
    for path in (project.tmp / "top.v", report):
        path.write_text("module dummy(input a, output b); assign b = a; endmodule\n")
        changed = {"lvs.my_file": str(path)}
        par = project.hooks("par", **changed)
        path.write_text("// another text\n")
        assert project.hooks("par", **changed) == par, path


def test_submit_settings_and_outputs_that_a_hook_names_do_not_count(project) -> None:
    par = project.hooks("par")
    assert project.hooks("par", **{"drc.submit.command": "none", "synthesis.outputs.sdc": "x.sdc"}) == par


def test_the_projects_own_technology_counts_and_one_of_the_hammer_package_does_not(project, monkeypatch) -> None:
    plugin = project.tmp / "plugins" / "word_tech"
    plugin.mkdir(parents=True)
    (plugin / "__init__.py").write_text(TECH)
    (plugin / "word_tech.tech.json").write_text(json.dumps(
        {"name": "word_tech", "grid_unit": "0.001", "time_unit": "1 ns", "installs": [], "libraries": []}))
    monkeypatch.syspath_prepend(str(plugin.parent))
    settings = [{"vlsi.core.technology": "word_tech", "timing.my_unused": value} for value in (1, 2)]
    first, second = (project.hooks("par", **changes) for changes in settings)
    assert first != second
    monkeypatch.setattr(code_fingerprints, "_HAMMER", os.path.realpath(str(project.tmp)))
    first, second = (project.hooks("par", **changes) for changes in settings)
    sys.modules.pop("word_tech")
    assert first == second
