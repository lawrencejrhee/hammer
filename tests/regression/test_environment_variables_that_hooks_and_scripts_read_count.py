import importlib.util
import json
import os
import shutil
import sys
import uuid

import pytest

from hammer.vlsi import HammerDriver, HammerDriverOptions, HammerTool, code_fingerprints, fingerprints
from tests.utils.program_flow import ProgramFlow

STAGES = ("syn", "par", "drc", "lvs")
TAGS = {"syn": "synthesis", "par": "par", "drc": "drc", "lvs": "lvs"}

TECH = '''import os

from hammer.tech import HammerTechnology
from hammer.vlsi import HammerTool


def tech_plan(x: HammerTool) -> bool:
    x.append(os.environ.get("SITE_TECH", "none"))
    return True


class EnvTech(HammerTechnology):
    def get_tech_par_hooks(self, tool_name):
        return [HammerTool.make_persistent_hook(tech_plan)]


tech = EnvTech()
'''

TOOL = '''import os

from hammer.par.nop import NopPlaceAndRoute


class SitePar(NopPlaceAndRoute):
    def effort(self) -> str:
        return os.environ.get("SITE_EFFORT", "low")


tool = SitePar
'''

DRIVER = '''import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from hammer.vlsi import CLIDriver, HammerTool
from {hooks} import drc_plan, par_plan


class ProjectDriver(CLIDriver):
    def get_extra_par_hooks(self):
        return [HammerTool.make_persistent_hook(par_plan)]

    def get_extra_drc_hooks(self):
        return [HammerTool.make_persistent_hook(drc_plan)]
'''

HOOKS = '''import os

from hammer.vlsi import HammerTool

{top}


def par_plan(x: HammerTool) -> bool:
    {code}
    return True


def drc_plan(x: HammerTool) -> bool:
    x.append("set site " + str(os.environ.get("SITE_DRC")))
    return True
'''


class Project:
    """A project folder with its build folder, hooks for par and DRC, and its own technology and par tool."""

    def __init__(self, tmp_path, monkeypatch, capsys) -> None:
        self.tmp, self.mp, self.capsys = tmp_path, monkeypatch, capsys
        self.work, self.obj = tmp_path / "project", tmp_path / "project" / "build"
        self.driver_name, self.hooks_name = (f"{kind}_{uuid.uuid4().hex[:8]}" for kind in ("driver", "hooks"))
        self.write("src/top.v", "module dummy(input a, output b); assign b = a; endmodule\n")
        self.write(f"{self.driver_name}.py", DRIVER.format(hooks=self.hooks_name))
        self.hook("pass")
        self.write("../plugins/site_par/__init__.py", TOOL)
        self.write("../plugins/site_par/defaults.yml", "par.site_par.version: 1\n")
        self.write("../plugins/site_par/setup.tcl", "set mode $env(SITE_MODE)\n")
        self.tech()
        (tmp_path / "mock").mkdir()

    def write(self, name, text="0\n") -> str:
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return str(path)

    def hook(self, code, top="") -> None:
        self.write(f"{self.hooks_name}.py", HOOKS.format(code=code, top=top))

    def tech(self, drc="// rules\n", lvs="// rules\n", **config) -> None:
        self.write("../plugins/env_tech/__init__.py", TECH)
        for stage, text in (("drc", drc), ("lvs", lvs)):
            path = self.write(f"../pdk/{stage}/{stage}.rul", text)
            config[f"{stage}_decks"] = [{"tool_name": "nop", "deck_name": stage, "path": path}]
        self.write("../plugins/env_tech/env_tech.tech.json", json.dumps(dict(config, **{
            "name": "env_tech", "grid_unit": "0.001", "time_unit": "1 ns", "installs": [], "libraries": []})))

    def config(self, **settings) -> str:
        return self.write("../config.json", json.dumps(dict({
            "vlsi.core.technology": "env_tech",
            "vlsi.core.synthesis_tool": "hammer.synthesis.mocksynth",
            "vlsi.core.par_tool": "hammer.par.nop",
            "vlsi.core.drc_tool": "hammer.drc.nop",
            "vlsi.core.lvs_tool": "hammer.lvs.nop",
            "vlsi.inputs.hierarchical.config_source": "none",
            "vlsi.technology.extra_macro_sizes": [],
            "synthesis.inputs.top_module": "dummy",
            "synthesis.inputs.input_files": ["src/top.v"],
            "synthesis.mocksynth.temp_folder": str(self.tmp / "mock"),
        }, **settings)))

    def cli(self):
        for name in (self.driver_name, self.hooks_name):
            sys.modules.pop(name, None)
        spec = importlib.util.spec_from_file_location(self.driver_name, str(self.work / f"{self.driver_name}.py"))
        mod = importlib.util.module_from_spec(spec)
        self.mp.setitem(sys.modules, self.driver_name, mod)
        spec.loader.exec_module(mod)
        return mod.ProjectDriver()

    def fingerprints(self, stage, **settings) -> dict:
        """The stage's fingerprints, computed in a fresh driver as each action does."""
        for memo in ("_LITERALS", "_SOURCES"):
            self.mp.setattr(code_fingerprints, memo, {})
        driver = HammerDriver(HammerDriverOptions(
            environment_configs=[], project_configs=[self.config(**settings)], log_file=str(self.tmp / "log.txt"),
            obj_dir=str(self.obj)))
        cli = self.cli()
        extra = {"par": cli.get_extra_par_hooks, "drc": cli.get_extra_drc_hooks}.get(stage, list)()
        return fingerprints.stage_fingerprints(driver, cli, stage, extra)

    def counts(self, stage, *names, **settings) -> list:
        """For each variable, one after the other, the fingerprints of the stage that change when it is set."""
        found, before = [], self.fingerprints(stage, **settings)
        for name in names:
            self.mp.setenv(name, "one")
            after = self.fingerprints(stage, **settings)
            found.append({key.partition("_fingerprint")[0] for key in after if after[key] != before[key]})
            before = after
        for name in names:
            self.mp.delenv(name)
        return found

    def syn(self, **settings) -> str:
        self.capsys.readouterr()
        with pytest.raises(SystemExit) as cm:
            self.cli().main(args=["syn", "-p", self.config(**settings), "-o", str(self.tmp / "out.json"), "--obj_dir",
                                  str(self.obj), "--log", str(self.tmp / "log.txt")])
        out = self.capsys.readouterr().out
        assert cm.value.code == 0, out
        return out


@pytest.fixture
def project(tmp_path, monkeypatch, capsys):
    names = ("HAMMER_PD_CACHE", "HAMMER_AIRFLOW_DESIGN", "HAMMER_SUBSTEP_RESUME", "HAMMER_PD_COLLAT_DEBUG")
    for name in names + tuple(name for name in os.environ if name.startswith("SITE_")):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "0")
    monkeypatch.syspath_prepend(str(tmp_path / "plugins"))
    p = Project(tmp_path, monkeypatch, capsys)
    monkeypatch.chdir(p.work)
    yield p
    own = ("env_tech", "site_par", "site_names", p.driver_name, p.hooks_name)
    for name in [name for name in sys.modules if name.split(".")[0] in own]:
        sys.modules.pop(name)


PLAIN_READS = (
    'os.environ["{0}"]', "os.environ['{0}']", 'os.environ.get("{0}", "low")', "os.environ.get(\n        '{0}')",
    'os.getenv("{0}")', '"{0}" in os.environ', '"{0}" not in environ', 'environ["{0}"]', 'getenv("{0}", "low")',
    'os.environ.copy()["{0}"]',
    'f"{{os.environ[\'{0}\']}}"', '"set note $env({0})"', '"set note $::env({0})"', '"info exists ::env({0})"',
    '"set note [getenv {0}]"', "'set note [getenv \"{0}\"]'")
OTHER_READS = (
    ("from os import environ as outside", 'outside["SITE_NOTE"]'), ('NAME = "SITE_NOTE"', "os.environ[NAME]"),
    ('NAME = "SITE_NOTE"', "os.getenv(NAME)"), ("from site_names import NAME", "os.environ[NAME]"),
    ('NOTE = os.environ.get("SITE_NOTE")', "NOTE"),
    ('def site(name):\n    return os.environ.get(name, "none")', 'site("SITE_NOTE")'),
    ("", '[os.environ.get(name) for name in ("SITE_NOTE", "SITE_B")]'), ("env = os.environ.copy()", 'env["SITE_NOTE"]'),
    ("", 'dict(os.environ, A="1").get("SITE_NOTE")'), ("", 'os.path.expandvars("$SITE_NOTE/a.tcl")'),
    ("", 'os.path.expandvars("${SITE_NOTE}/a.tcl")'))


def test_every_plain_way_to_read_a_variable_in_hook_code_counts_for_the_stage_of_the_hook(project) -> None:
    names = [f"SITE_READ_{i}" for i in range(len(PLAIN_READS))]
    reads = [read.format(name) for name, read in zip(names, PLAIN_READS)] + ['"SITE_NOTE"']
    project.hook("\n    ".join(f"x.append(str({read}))" for read in reads), "from os import environ, getenv")
    found = dict(zip(reads, project.counts("par", *names, "SITE_NOTE")))
    assert found == dict({read: {"par.hooks"} for read in reads}, **{'"SITE_NOTE"': set()})
    assert project.counts("drc", names[0], "SITE_DRC") == [set(), {"drc.hooks"}]


@pytest.mark.parametrize("top, read", OTHER_READS)
def test_a_name_that_hook_code_works_out_counts(project, top, read) -> None:
    project.write("site_names.py", 'NAME = "SITE_NOTE"\n')
    project.hook(f"x.append(str({read}))", top)
    assert project.counts("par", "SITE_NOTE") == [{"par.hooks"}]


def test_a_variable_that_hook_code_writes_adds_nothing(project) -> None:
    project.hook('os.environ["SITE_NOTE"] = os.environ.get("SITE_OTHER", "")\n    os.environ.update(SITE_B="1")')
    assert project.counts("par", "SITE_NOTE", "SITE_B", "SITE_OTHER") == [set(), set(), {"par.hooks"}]


def test_each_value_counts_and_no_value_is_the_same_as_before(project, monkeypatch) -> None:
    project.hook('x.append(os.environ.get("SITE_NOTE", "none"))')
    found = [project.fingerprints("par")]
    for value in ("", "one", "two"):
        monkeypatch.setenv("SITE_NOTE", value)
        found.append(project.fingerprints("par"))
    assert len({values["par.hooks_fingerprint_sha256"] for values in found}) == 4
    monkeypatch.delenv("SITE_NOTE")
    assert project.fingerprints("par") == found[0]


PERSONAL = (
    "HOME", "USER", "LOGNAME", "PWD", "OLDPWD", "SHELL", "PATH", "HOSTNAME", "TMPDIR", "DISPLAY", "TERM", "LANG",
    "LC_ALL", "LD_LIBRARY_PATH", "LM_LICENSE_FILE", "CDS_LIC_FILE", "HAMMER_NOTE", "SLEDGE_NOTE", "AIRFLOW_NOTE",
    "SLURM_JOB_ID", "LSB_JOBID", "JOB_ID", "PBS_JOBID", "TMP", "GITHUB_TOKEN")


def test_a_variable_that_says_who_or_where_somebody_is_adds_nothing(project, monkeypatch) -> None:
    project.hook("\n    ".join(f'x.append(os.environ.get("{name}", "") + "$env({name})")' for name in PERSONAL))
    found = []
    for folder in ("one", "two"):
        for name in PERSONAL:
            monkeypatch.setenv(name, str(project.tmp / folder / name))
        found.append(project.fingerprints("par"))
    assert found[0] == found[1]


@pytest.mark.parametrize("name", ["TEMP", "COLUMNS", "LINES", "TOKEN_WIDTH"])
def test_a_variable_that_can_be_a_choice_of_the_design_counts(project, monkeypatch, name) -> None:
    project.hook(f'x.append("set v $env({name})")')
    found = []
    for value in ("25", "125"):
        monkeypatch.setenv(name, value)
        found.append(project.fingerprints("par"))
    assert found[0] != found[1]


def test_a_variable_that_names_files_counts_with_what_is_in_them(project, monkeypatch) -> None:
    settings = {"par.my_commands": "source $env(SITE_SCRIPT)"}
    absolute = project.write("tcl/absolute.tcl", "set mode $env(SITE_MODE)\n")
    for name in ("tcl/typed.tcl", "tcl/run.tcl", "tcl/a.tcl", "tcl/b.tcl", "build/par-rundir/own.tcl"):
        project.write(name)
    counts = {"tcl/absolute.tcl": absolute, "tcl/typed.tcl": "tcl/typed.tcl", "tcl/run.tcl": "../../tcl/run.tcl",
              "tcl/a.tcl": "tcl/a.tcl:tcl/b.tcl", "tcl/b.tcl": "tcl/a.tcl tcl/b.tcl"}
    for name, value in dict(counts, **{"build/par-rundir/own.tcl": "own.tcl"}).items():
        monkeypatch.setenv("SITE_SCRIPT", value)
        before = project.fingerprints("par", **settings)
        project.write(name, "# another text\n" + (project.work / name).read_text())
        assert (project.fingerprints("par", **settings) == before) == (name not in counts), name
    monkeypatch.setenv("SITE_SCRIPT", absolute)
    assert project.counts("par", "SITE_MODE", **settings) == [{"par.collateral"}]


WRITING_TCL = (
    "report_timing > $env(SITE_NOTE)", "report_timing >> $::env(SITE_NOTE)", 'write_sdc -version 2.0 "$env(SITE_NOTE)"',
    "if {$done} { write_db $env(SITE_NOTE) }", "defOut -routing $env(SITE_NOTE)", "set f [open $::env(SITE_NOTE) w]",
    "redirect -file $env(SITE_NOTE) {report_area}", "check_design -out_file $env(SITE_NOTE)",
    "set report $env(SITE_NOTE)\nreport_area > $report", 'set report "$env(SITE_NOTE)"; write_db ${report}; set a 1')
READING_TCL = (
    "source $env(SITE_NOTE); set a 1", "source $env(SITE_NOTE) > a.log", "set f [open $env(SITE_NOTE) r]",
    "report_area > a.rpt; source $env(SITE_NOTE)", "report_area > $env(SITE_NOTE).rpt; source $env(SITE_NOTE)",
    "write_stream -map_file $env(SITE_NOTE) out.gds", "write_stream out.gds -merge {$env(SITE_NOTE)}",
    "set plan $env(SITE_NOTE)\nsource $plan\nset plan a.rpt\nreport_area > $plan")
WRITING_CODE = (
    'open(os.environ["SITE_NOTE"], "a").write("done")', 'open(os.environ.get("SITE_NOTE", "x"), mode="w+").close()',
    'log: str = os.environ["SITE_NOTE"]\n        with open(log, "a") as f:\n            f.write("done")',
    'self.append("report_timing > $env(SITE_NOTE)")')
READING_CODE = (
    'self.append(open(os.environ["SITE_NOTE"]).read().replace("b", "a"))',
    'self.append(open(os.environ.get("SITE_NOTE", "w")).read())', 'self.append("source $env(SITE_NOTE)")',
    'open("a.txt", "w").write(open(os.environ["SITE_NOTE"]).read())',
    'plan = os.environ["SITE_NOTE"]\n        open(plan + ".out", "w").write(open(plan).read())',
    'plan = os.environ["SITE_NOTE"]\n        text = open(plan).read()\n'
    '        open(os.path.basename(plan), "w").write(text)',
    'path = os.environ["SITE_NOTE"]\n        self.append(open(path).read())\n\n    def save(self, path) -> None:\n'
    '        open(path, "w").write("done")')


@pytest.mark.parametrize("text", WRITING_TCL + READING_TCL + WRITING_CODE + READING_CODE)
def test_the_text_of_a_file_counts_unless_the_file_is_written(project, monkeypatch, text) -> None:
    settings = {"par.my_commands": text}
    if text in WRITING_CODE + READING_CODE:
        settings = {"vlsi.core.par_tool": "site_par"}
        code = TOOL.replace('return os.environ.get("SITE_EFFORT", "low")', text)
        project.write("../plugins/site_par/__init__.py", code)
    found = []
    for name, content in (("one.txt", "1"), ("two.txt", "1"), ("two.txt", "2")):
        monkeypatch.setenv("SITE_NOTE", project.write(name, content))
        found.append(project.fingerprints("par", **settings))
    assert found[0] != found[1]
    assert (found[1] == found[2]) == (text in WRITING_TCL + WRITING_CODE)


@pytest.mark.parametrize("code", (
    'open(os.environ["SITE_NOTE"], "a").write("done")', 'Path(os.environ["SITE_NOTE"]).write_text("done")',
    'shutil.copy("a.gds", os.environ["SITE_NOTE"])', 'x.append("report_timing > " + os.environ["SITE_NOTE"])',
    'x.append(f"write_sdc {os.environ[\'SITE_NOTE\']}")', 'x.append("check_design -out_file $env(SITE_NOTE)")'))
def test_the_value_and_not_the_text_of_a_file_that_hook_code_writes_counts(project, monkeypatch, code) -> None:
    project.hook(code, "import shutil\nfrom pathlib import Path")
    found = []
    for name, content in (("one.txt", "1"), ("two.txt", "1"), ("two.txt", "2")):
        monkeypatch.setenv("SITE_NOTE", project.write(name, content))
        found.append(project.fingerprints("par"))
    assert found[0] != found[1] == found[2]


def test_the_text_of_a_file_that_a_rule_deck_writes_does_not_count(project, monkeypatch) -> None:
    deck = 'DRC RESULTS DATABASE "$SITE_NOTE" ASCII\nINCLUDE "$SITE_B"\n'
    settings = {"drc.my_rules": project.write("rules/site.rul", deck)}
    monkeypatch.setenv("SITE_NOTE", project.write("site.db", "1"))
    monkeypatch.setenv("SITE_B", project.write("site.rul", "1"))
    before = project.fingerprints("drc", **settings)
    project.write("site.db", "2")
    assert project.fingerprints("drc", **settings) == before
    project.write("site.rul", "2")
    assert project.fingerprints("drc", **settings) != before


def test_the_text_of_a_log_does_not_count(project, monkeypatch) -> None:
    settings = {"par.my_commands": "puts $env(SITE_NOTE)"}
    monkeypatch.setenv("SITE_NOTE", project.write("site.log", "1"))
    before = project.fingerprints("par", **settings)
    project.write("site.log", "2")
    assert project.fingerprints("par", **settings) == before


def test_two_copies_of_the_project_get_the_same_value_for_a_folder_inside(project, monkeypatch) -> None:
    project.hook('x.append(os.environ["SITE_FILES"])')
    monkeypatch.setenv("SITE_FILES", str(project.work / "files"))
    mine = project.fingerprints("par")
    copy = project.tmp / "copy"
    shutil.copytree(str(project.work), str(copy))
    monkeypatch.chdir(copy)
    for name, value in (("work", copy), ("obj", copy / "build")):
        monkeypatch.setattr(project, name, value)
    assert project.fingerprints("par") != mine
    monkeypatch.setenv("SITE_FILES", str(copy / "files"))
    assert project.fingerprints("par") == mine


def test_a_variable_that_a_script_or_setting_reads_counts_for_each_stage_that_has_it(project) -> None:
    script = project.write("src/top.sdc", "set period $env(SITE_SDC)\n")
    settings = {"vlsi.inputs.custom_sdc_files": [script], "vlsi.inputs.custom_sdc_constraints": ["f [getenv SITE_B]"],
                "par.my_script": project.write("tcl/par.tcl", "set note $::env(SITE_PAR)\n"),
                "par.my_commands": "set note $env(SITE_PAR_B)"}
    for stage in STAGES:
        mine = {f"{TAGS[stage]}.collateral"}
        par = mine if stage == "par" else set()
        found = project.counts(stage, "SITE_SDC", "SITE_B", "SITE_PAR", "SITE_PAR_B", **settings)
        assert found == [mine, mine, par, par], stage


def test_a_script_that_hook_code_names_brings_its_variables(project) -> None:
    project.write("tcl/floor.tcl", "set note $env(SITE_NOTE)\n")
    project.hook('x.append("source " + os.path.join(os.path.dirname(__file__), "tcl/floor.tcl"))')
    assert project.counts("par", "SITE_NOTE") == [{"par.hooks"}]
    assert project.counts("drc", "SITE_NOTE") == [set()]


RULES = (
    'INCLUDE "${0}/density.rul"', "#IFDEF ${0}", 'x = "${{{0}}}"', "VARIABLE {0} ENVIRONMENT",
    'variable "{0}" environment', 'x = ENV["{0}"]', "x = ENV.fetch('{0}', '1')", "set x $env({0})",
    'x = getenv("{0}");')


def test_a_shell_command_and_a_shell_script_of_hook_code_bring_their_variables(project) -> None:
    script = project.write("tools/plan.sh", "#!/bin/sh\necho ${SITE_EFFORT:-1} $SITE_NOTE\n")
    project.hook(f'subprocess.run(["sh", "{script}"], cwd=x.run_dir)\n    os.system("echo $SITE_MODE > mode.txt")',
                 top="import subprocess")
    names = ("SITE_EFFORT", "SITE_NOTE", "SITE_MODE")
    assert project.counts("par", *names) == [{"par.hooks"}] * 3
    assert project.counts("drc", *names) == [set()] * 3


@pytest.mark.parametrize("stage", ["syn", "drc"])
def test_a_variable_in_a_script_that_only_the_scripts_of_a_run_name_counts(tmp_path, monkeypatch, capsys,
                                                                          stage) -> None:
    flow = ProgramFlow(tmp_path / "design", monkeypatch, capsys)
    flow.write("own.tcl", "source late.tcl\n")
    flow.write("late.tcl", "set note $env(SITE_NOTE)\nif {[info exists env(SITE_MODE)]} {set mode $env(SITE_MODE)}\n")
    flow.script = f"source {flow.root}/own.tcl\nsource {flow.root}/late.tcl\n"
    monkeypatch.delenv("SITE_MODE", raising=False)
    monkeypatch.setenv("SITE_NOTE", "one")
    assert [flow.run(stage)[0] for _ in range(2)] == [1, 0]
    for name, value in (("SITE_NOTE", "two"), ("SITE_MODE", "new"), ("SITE_MODE", None)):
        monkeypatch.delenv(name) if value is None else monkeypatch.setenv(name, value)
        starts, out = flow.run(stage)
        assert starts == 1 and f"${name} " in out
        monkeypatch.setenv("HOSTNAME", str(value))
        assert flow.run(stage)[0] == 0


def test_a_variable_that_a_hook_sets_for_a_script_runs_nothing_again(tmp_path, monkeypatch, capsys) -> None:
    flow = ProgramFlow(tmp_path / "design", monkeypatch, capsys)
    start_program = flow.start_program

    def with_a_variable(x: HammerTool) -> bool:
        monkeypatch.setenv("SITE_NOTE", x.get_setting("my.note"))
        return start_program(x)
    monkeypatch.setattr(flow, "steps", [HammerTool.make_step_from_function(with_a_variable)])
    flow.write("own.tcl", "set note $env(SITE_NOTE)\n")
    flow.script = f"source {flow.root}/own.tcl\n"
    for note, before in (("one", None), ("two", None), ("two", "of the terminal")):
        flow.settings["my.note"] = note
        for starts in (1, 0, 0):
            monkeypatch.setenv("SITE_NOTE", before) if before else monkeypatch.delenv("SITE_NOTE", raising=False)
            assert flow.run("par")[0] == starts, (note, before)


def test_every_way_to_read_a_variable_in_a_rule_deck_counts_for_its_stage(project) -> None:
    names = [f"SITE_RULE_{i}" for i in range(len(RULES))]
    text = "\n".join(["// rules, not SITE_NOTE"] + [rule.format(name) for name, rule in zip(names, RULES)])
    for mine, other in (("drc", "lvs"), ("lvs", "drc")):
        project.tech(**{mine: text})
        found = dict(zip(RULES, project.counts(mine, *names)))
        assert found == {rule: {f"{mine}.collateral"} for rule in RULES}
        assert project.counts(mine, "SITE_NOTE") == [set()]
        for stage in ("syn", "par", other):
            assert project.counts(stage, names[0]) == [set()], stage


def test_a_variable_in_the_rule_text_of_the_technology_and_in_other_rule_files_counts(project) -> None:
    text = 'INCLUDE "$SITE_NOTE/density.rul"\n'
    project.tech(additional_lvs_text=text)
    assert project.counts("lvs", "SITE_NOTE") == [{"lvs.collateral"}]
    assert project.counts("drc", "SITE_NOTE") == [set()]
    project.tech()
    apart = project.write("rules/apart.rul", text)
    found = [project.counts("drc", "SITE_NOTE", **{key: apart}) for key in ("my.rules", "technology.env_tech.rules")]
    assert found == [[{"drc.collateral"}]] * 2
    beside = project.write("../pdk/drc/switches.rul", text)
    for settings in ({}, {"technology.env_tech.rules": beside}, {"my.rules": apart}):
        assert project.counts("drc", "SITE_NOTE", **settings) == [{"drc.collateral"}]
        assert project.counts("par", "SITE_NOTE", **settings) == [set()]


def test_a_library_file_is_not_read_as_a_rule_deck(project) -> None:
    project.tech()
    path = project.work / "../plugins/env_tech/env_tech.tech.json"
    techfile = project.write("../pdk/qrc/all.tch", "$SITE_NOTE\n")
    path.write_text(json.dumps(dict(json.loads(path.read_text()), libraries=[{"qrc_techfile": techfile}])))
    before = project.fingerprints("drc")
    assert project.counts("drc", "SITE_NOTE") == [set()]
    project.write("../pdk/qrc/all.tch", "another\n")
    assert project.fingerprints("drc") != before


def test_the_projects_own_technology_and_tool_bring_their_variables(project) -> None:
    own = {"vlsi.core.par_tool": "site_par"}
    names = ("SITE_TECH", "SITE_EFFORT", "SITE_MODE")
    assert project.counts("par", *names, **own) == [{"par.hooks"}] * 3
    assert project.counts("par", *names) == [{"par.hooks"}, set(), set()]
    assert project.counts("drc", *names, **own) == [set()] * 3


def test_what_belongs_to_the_hammer_package_adds_nothing(project, monkeypatch) -> None:
    script = project.write("tcl/floor.tcl", "set note $env(SITE_NOTE)\n")
    project.hook(f'x.append(os.environ.get("SITE_NOTE", "") + "source {script}")')
    settings = {"vlsi.core.par_tool": "site_par", "vlsi.inputs.custom_sdc_files": [script]}
    monkeypatch.setattr(code_fingerprints, "_HAMMER", "")
    monkeypatch.setattr(fingerprints, "hammer_dir", lambda: os.path.realpath(str(project.tmp)))
    assert project.counts("par", "SITE_NOTE", "SITE_TECH", "SITE_EFFORT", "SITE_MODE", **settings) == [set()] * 4


def test_a_script_that_cannot_be_read_is_no_error(project, monkeypatch) -> None:
    (project.work / "tcl").mkdir()
    (project.work / "tcl" / "folder.tcl").mkdir()
    (project.work / "tcl" / "binary.tcl").write_bytes(b"\0\1$env(SITE_NOTE)")
    (project.work / "tcl" / "gone.tcl").symlink_to("nowhere.tcl")
    os.mkfifo(str(project.work / "tcl" / "pipe.tcl"))
    names = [str(project.work / "tcl" / f"{name}.tcl") for name in ("folder", "binary", "gone", "pipe")]
    assert project.counts("par", "SITE_NOTE", **{"vlsi.inputs.custom_sdc_files": names}) == [set()]
    monkeypatch.setenv("SITE_SCRIPT", names[-1])
    assert project.counts("par", "SITE_NOTE", **{"par.my_commands": "source $env(SITE_SCRIPT)"}) == [set()]


def test_syn_runs_again_with_another_value_and_is_skipped_otherwise(project, monkeypatch) -> None:
    settings = {"vlsi.inputs.custom_sdc_files": [project.write("src/top.sdc", "set period $env(SITE_PERIOD)\n")]}
    monkeypatch.setenv("SITE_PERIOD", "2")
    project.syn(**settings)
    assert "can skip syn" in project.syn(**settings)
    monkeypatch.setenv("HOSTNAME", "another")
    assert "can skip syn" in project.syn(**settings)
    for value in ("3", None):
        if value is None:
            monkeypatch.delenv("SITE_PERIOD")
        else:
            monkeypatch.setenv("SITE_PERIOD", value)
        assert "can skip syn" not in project.syn(**settings)
        assert "can skip syn" in project.syn(**settings)
