import hashlib
import importlib.util
import json
import os
import shutil
import sys
import uuid

import pytest

from hammer.vlsi import (HammerDriver, HammerDriverOptions, code_fingerprints, fingerprints, hook_files,
                         rtl_check)

STAGES = ("syn", "par", "drc", "lvs")
DECKS = {"drc": "../pdk/drc/drc.rul", "lvs": "../pdk/lvs/lvs.rul"}
TOP = "module dummy(input a, output b); assign b = a; endmodule\n"

TECH = '''from hammer.tech import HammerTechnology


class DeckTech(HammerTechnology):
    pass


tech = DeckTech()
'''

HOOKS = '''import os
import shutil
from pathlib import Path

from hammer.vlsi import HammerTool

AT_LOAD = os.path.join(os.getcwd(), "tcl/at_load.txt")


def par_plan(x: HammerTool) -> bool:
    x.append(open("tcl/typed.txt").read())
    x.append(open(os.path.join("tcl", "joined.txt")).read())
    x.append((Path(__file__).parent / "beside" / "deep.txt").read_text())
    x.append(open("plain.txt").read())
    x.append("source ../../tcl/hook_outer.tcl")
    here, chip = os.path.dirname(os.path.abspath(__file__)), os.environ["CHIP_FILES"]
    x.append(f"source {here}/beside/fstring.tcl")
    x.append("source %s/beside/percent.tcl" % here)
    x.append("source {}/beside/format.tcl".format(here))
    x.append("source $env(CHIP_FILES)/tcl/env.tcl")
    x.append(f"source {chip}/tcl/chip.tcl")
    x.append(open(os.path.join(os.environ["CHIP_FILES"], "deep", "chip.txt")).read())
    x.append("source " + os.environ["CHIP_SCRIPT"])
    with open(os.environ["CHIP_OUTPUT"], "w") as f:
        f.write("done")
    x.append("source " + os.path.join(x.get_setting("my.held_folder"), "set", "held.tcl"))
    with open(os.path.join(os.environ["CHIP_FILES"], "deep", "report.txt"), "w") as f:
        f.write("done")
    report = os.path.join(chip, "deep", "variable.rpt")
    x.append(f"report_timing > {chip}/deep/fstring.rpt\\nreport_area > {report}")
    x.append("write_db " + chip + "/deep/plus.db")
    x.append("report_power > {}/deep/format.rpt".format(chip))
    x.append("report_timing > ../../reports/timing.rpt; write_db ../../reports/saved.db")
    x.append("defOut -routing ../../reports/top.def\\nset f [open ../../reports/list.txt w]")
    with open("reports/summary.txt", "w") as f:
        f.write("done")
    table = os.path.join("reports", "table.csv")
    with open(table, "w") as f:
        f.write("done")
    Path("reports/stamp.txt").write_text("done")
    shutil.copy(os.path.join(x.run_dir, "top.gds"), "reports/top.gds")
    return True
'''
READ_BY_THE_HOOK = ("tcl/typed.txt", "tcl/joined.txt", "tcl/at_load.txt", "plain.txt", "tcl/hook_outer.tcl",
                    "tcl/hook_inner.tcl", "beside/deep.txt", "beside/fstring.tcl", "beside/percent.tcl",
                    "beside/format.tcl", "files/tcl/env.tcl", "files/tcl/chip.tcl", "files/deep/chip.txt",
                    "held/set/held.tcl", "tcl/chip_script.tcl", "tcl/chip_script_inner.tcl")
WRITTEN_BY_THE_HOOK = ("reports/timing.rpt", "reports/saved.db", "reports/top.def", "reports/list.txt",
                       "reports/summary.txt", "reports/table.csv", "reports/stamp.txt", "reports/top.gds",
                       "files/deep/report.txt", "files/deep/variable.rpt", "files/deep/fstring.rpt",
                       "files/deep/plus.db", "files/deep/format.rpt", "reports/chip_output.tcl")

DRIVER = '''import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from hammer.vlsi import CLIDriver, HammerTool
from {hooks}.par_hooks import par_plan


class ProjectDriver(CLIDriver):
    def get_extra_par_hooks(self):
        return [HammerTool.make_persistent_hook(par_plan)]
'''


class Project:
    """A project folder with its build folder, and a technology that brings a DRC and an LVS deck."""

    def __init__(self, tmp_path, monkeypatch, capsys) -> None:
        self.tmp, self.mp, self.capsys = tmp_path, monkeypatch, capsys
        self.last = (None, None)
        self.work, self.obj = tmp_path / "project", tmp_path / "project" / "build"
        self.driver_name, self.hooks_name = (f"{kind}_{uuid.uuid4().hex[:8]}" for kind in ("driver", "hooks"))
        self.write("src/top.v", TOP)
        self.write(f"{self.driver_name}.py", DRIVER.format(hooks=self.hooks_name))
        self.write(f"{self.hooks_name}/__init__.py", "")
        self.write(f"{self.hooks_name}/par_hooks.py", HOOKS)
        self.tech()
        (tmp_path / "mock").mkdir()

    def write(self, name, text="0\n") -> str:
        self.last = (None, None)
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return str(path)

    def tech(self, **config) -> None:
        self.write("../plugins/deck_tech/__init__.py", TECH)
        for stage, deck in DECKS.items():
            path = self.write(deck, "// rules\n")
            config[f"{stage}_decks"] = [{"tool_name": "nop", "deck_name": stage, "path": path}]
        self.write("../plugins/deck_tech/deck_tech.tech.json", json.dumps(dict(config, **{
            "name": "deck_tech", "grid_unit": "0.001", "time_unit": "1 ns", "installs": [], "libraries": []})))

    def config(self, **settings) -> str:
        return self.write("../config.json", json.dumps(dict({
            "vlsi.core.technology": "deck_tech",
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
        spec = importlib.util.spec_from_file_location(self.driver_name, str(self.work / f"{self.driver_name}.py"))
        mod = importlib.util.module_from_spec(spec)
        self.mp.setitem(sys.modules, self.driver_name, mod)
        spec.loader.exec_module(mod)
        return mod.ProjectDriver()

    def fingerprints(self, stage, **settings) -> dict:
        """The stage's fingerprints, computed in a fresh driver as each action does."""
        self.mp.setattr(code_fingerprints, "_LITERALS", {})
        driver = HammerDriver(HammerDriverOptions(
            environment_configs=[], project_configs=[self.config(**settings)], log_file=str(self.tmp / "log.txt"),
            obj_dir=str(self.obj)))
        cli = self.cli()
        return fingerprints.stage_fingerprints(driver, cli, stage, cli.get_extra_par_hooks() if stage == "par" else [])

    def changed(self, stage, name, **settings) -> set:
        """The fingerprints of the stage that another text in the file changes."""
        before = self.last[1] if self.last[0] == (stage, settings) else self.fingerprints(stage, **settings)
        path = self.work / name
        self.write(name, (path.read_text() if path.exists() else "") + "\n// another text\n")
        after = self.fingerprints(stage, **settings)
        self.last = ((stage, settings), after)
        return {key.partition("_fingerprint")[0] for key in before if before[key] != after[key]}

    def counted(self, stage, names, **settings) -> dict:
        """The fingerprints of the stage that each of these files belongs to, from the lines that they are made of."""
        lines = self.tmp / "lines.txt"
        for i, name in enumerate(names):
            path = self.work / name
            self.write(name, (path.read_text() if path.exists() else "") + f"\n// text {i}\n")
        self.mp.setenv("HAMMER_PD_COLLAT_DEBUG", str(lines))
        self.fingerprints(stage, **settings)
        self.mp.delenv("HAMMER_PD_COLLAT_DEBUG")
        found = [line.split("\t", 1) for line in lines.read_text().splitlines()]
        lines.unlink()
        marks = {name: (hashlib.sha256((self.work / name).read_bytes()).hexdigest(), os.path.normpath(self.work / name))
                 for name in names}
        return {name: {scope for scope, line in found if text in line or path in line}
                for name, (text, path) in marks.items()}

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
    for name in ("HAMMER_PD_CACHE", "HAMMER_AIRFLOW_DESIGN", "HAMMER_SUBSTEP_RESUME", "HAMMER_PD_COLLAT_DEBUG", "dir"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "0")
    monkeypatch.syspath_prepend(str(tmp_path / "plugins"))
    p = Project(tmp_path, monkeypatch, capsys)
    monkeypatch.chdir(p.work)
    yield p
    for name in [n for n in sys.modules if n.split(".")[0] in ("deck_tech", p.driver_name, p.hooks_name)]:
        sys.modules.pop(name)


def test_a_relative_setting_counts_from_the_folder_where_the_command_is_typed(project) -> None:
    project.write("plans/plan.txt")
    project.write("plans/drc.txt")
    settings = {"my.plan": "plans/plan.txt", "drc.my_plan": ["./plans/drc.txt"], "my.version": "1.5", "my.dir": "plans"}
    for stage in STAGES:
        assert project.changed(stage, "plans/plan.txt", **settings) == {"vlsi.collateral"}, stage
        assert project.changed(stage, "plans/drc.txt", **settings) == ({"drc.collateral"} if stage == "drc" else set())


def test_a_setting_relative_to_the_run_folder_counts_for_each_stage_alone(project) -> None:
    for name in ("constraints/io.sdc", "tcl/floor.tcl", "out.def", "build/lists/cells.txt"):
        project.write(name)
    settings = {"vlsi.inputs.custom_sdc_files": ["../../constraints/io.sdc"], "my.cells": "build/lists/cells.txt",
                "par.my_commands": "source ../../tcl/floor.tcl\nwrite_def ../../out.def\n"}
    assert len({project.fingerprints(stage, **settings)["vlsi.collateral_fingerprint_sha256"] for stage in STAGES}) == 1
    for stage in STAGES:
        tag = fingerprints.FINGERPRINT_STAGES[stage]
        for name in ("constraints/io.sdc", "build/lists/cells.txt"):
            assert project.changed(stage, name, **settings) == {f"{tag}.collateral"}, (stage, name)
        assert project.changed(stage, "tcl/floor.tcl", **settings) == ({"par.collateral"} if stage == "par" else set())
        assert project.changed(stage, "out.def", **settings) == set()


def test_a_file_that_the_commands_of_a_setting_write_does_not_count(project, monkeypatch) -> None:
    monkeypatch.setenv("CHIP_REPORTS", str(project.work / "reports"))
    commands = ["set r ../../reports/a.rpt\nreport_area > $r", "write_sdc ../../reports/a.rpt",
                "set r $env(CHIP_REPORTS)/a.rpt; report_area > $r; set a 1", "puts {See ../../reports/a.log}"]
    for command in commands:
        name = "reports/a.log" if "a.log" in command else "reports/a.rpt"
        assert project.changed("par", name, **{"par.my_commands": command}) == set(), command


def test_a_file_of_the_own_run_folder_and_a_missing_one_do_not_count(project) -> None:
    outer = project.write("tcl/outer.tcl", "source made.tcl\nsource ../build/par-rundir/made.tcl\n")
    settings = {"par.my_report": "reports/area.rpt", "my.plan": "plans/plan.txt", "par.my_script": "../../tcl/new.tcl",
                "par.my_outer": outer}
    before = project.fingerprints("par", **settings)
    for name in ("reports/area.rpt", "made.tcl"):
        project.write(f"build/par-rundir/{name}")
    assert project.fingerprints("par", **settings) == before
    assert project.changed("par", "tcl/new.tcl", **settings) == {"par.collateral"}


def test_scripts_are_followed_through_every_level_and_loops_end(project) -> None:
    outer = project.write("src/outer.sdc", f"source {project.work}/src/inner.sdc\n")
    project.write("src/inner.sdc", "read_sdc deep/one.sdc\n# source deep/comment.tcl\nsource gone.tcl\n")
    project.write("src/deep/one.sdc", "source ../outer.sdc\nsource inner.sdc\n")
    project.write("src/deep/comment.tcl")
    settings = {"vlsi.inputs.custom_sdc_files": [outer]}
    for stage in ("syn", "par"):
        for name in ("src/inner.sdc", "src/deep/one.sdc"):
            assert project.changed(stage, name, **settings) == {"vlsi.collateral"}, (stage, name)
        assert project.changed(stage, "src/deep/comment.tcl", **settings) == set()
    found = fingerprints.NameLookup([str(project.work)]).behind([(outer, "tcl")])
    assert [os.path.basename(named.path) for named in found] == ["inner.sdc", "one.sdc"]


def test_a_script_found_from_the_run_folder_counts_for_each_stage_alone(project) -> None:
    outer = project.write("src/outer.sdc", "source ../../tcl/run.tcl\n")
    project.write("tcl/run.tcl", "source more/last.tcl\n")
    project.write("tcl/more/last.tcl")
    for stage, tag in (("syn", "synthesis"), ("par", "par")):
        for name in ("tcl/run.tcl", "tcl/more/last.tcl"):
            assert project.changed(stage, name, **{"vlsi.inputs.custom_sdc_files": [outer]}) == {f"{tag}.collateral"}


@pytest.mark.parametrize("command", [
    "source {folder}/extra.tcl", "source -echo -verbose {folder}/extra.tcl", 'read_sdc -mode func "{folder}/extra.tcl"',
    "source $env(CHIP_SCRIPTS)/extra.tcl", "source [file join $::env(CHIP_SCRIPTS) extra.tcl]",
    'source "$dir/extra.tcl"', "source ${{dir}}/extra.tcl", "source [file join [file dirname [info script]] extra.tcl]",
    "source [file dirname [file normalize [info script]]]/extra.tcl", "if {{$fast}} {{ source extra.tcl }}",
    "catch {{source \\\n  extra.tcl}} message", "set x 1; source extra.tcl; set y 2",
    "set d [file dirname [info script]]\nset ::f $d/extra\nsource $::f.tcl",
    "foreach f {{none.tcl extra.tcl}} {{\n  source $f\n}}", "foreach f [list none extra] {{ source ${{f}}.tcl }}",
    "set all {{none extra}}\nforeach f $all {{ source $f.tcl }}"])
def test_every_way_to_name_a_sourced_file(project, monkeypatch, command) -> None:
    monkeypatch.setenv("CHIP_SCRIPTS", str(project.work / "scripts"))
    project.write("scripts/extra.tcl")
    outer = project.write("scripts/outer.tcl", command.format(folder=project.work / "scripts") + "\n")
    assert project.changed("par", "scripts/extra.tcl", **{"par.my_script": outer}) == {"par.collateral"}


@pytest.mark.parametrize("folder", ["my files", "fl\u00e4che"])
def test_a_name_with_a_blank_in_quotes_or_braces_and_one_with_any_letters_count(project, folder) -> None:
    outer = project.write("src/outer.sdc", f'source "{folder}/a.tcl"\nsource {{{folder}/b.tcl}}\n')
    project.write("src/top.v", f'{TOP}module rom; reg m [0:1]; initial $readmemh("{folder}/rom.hex", m); endmodule\n')
    project.write(DECKS["drc"], f'INCLUDE "{project.work}/{folder}/c.rul"\n')
    for name in ("a.tcl", "b.tcl", "rom.hex", "c.rul", "plan.txt"):
        project.write(f"{folder}/{name}")
    settings = {"par.my_script": outer, "par.my_plan": f"{folder}/plan.txt"}
    for stage, tag, names in (("par", "par", ("a.tcl", "b.tcl", "plan.txt")), ("syn", "synthesis", ("rom.hex",)),
                              ("drc", "drc", ("c.rul",))):
        for name in names:
            assert project.changed(stage, f"{folder}/{name}", **settings) == {f"{tag}.collateral"}, name


def test_scripts_are_followed_when_the_build_folder_is_the_project_folder(project, monkeypatch) -> None:
    monkeypatch.setattr(project, "obj", project.work)
    project.write("src/inner.sdc")
    settings = {"vlsi.inputs.custom_sdc_files": [project.write("src/outer.sdc", "source src/inner.sdc\n")]}
    for stage, tag in (("syn", "synthesis"), ("par", "par")):
        assert project.changed(stage, "src/inner.sdc", **settings) == {f"{tag}.collateral"}


def test_a_script_of_drc_that_lvs_reads_brings_its_files_for_both(project) -> None:
    project.write("tcl/more.tcl")
    project.write("tcl/setup.sh")
    settings = {"vlsi.core.drc_tool": "hammer.drc.magic", "vlsi.core.lvs_tool": "hammer.lvs.netgen",
                "drc.magic.rcfile": project.write("rules/my.magicrc", "source tcl/more.tcl\n"),
                "drc.magic.magic_bin": project.write("bin/magic", "#!/bin/sh\nsource tcl/setup.sh\n")}
    for stage in ("drc", "lvs"):
        assert project.changed(stage, "tcl/more.tcl", **settings) == {f"{stage}.collateral"}
        assert project.changed(stage, "tcl/setup.sh", **settings) == set()


def test_a_rule_deck_brings_the_files_it_includes(project, monkeypatch) -> None:
    monkeypatch.setenv("MY_RULES", str(project.work / "rules"))
    for name in ("nested/more.rul", "own.rul", "text.rul", "picked.rul", "unused.rul", "more.tcl", "../../pdk/k.rb"):
        project.write(f"rules/{name}")
    project.write(DECKS["drc"], '// rules\nINCLUDE "$MY_RULES/density.rul"\n# %include ../k.rb\n'
                                "  include ../../project/rules/own.rul\n")
    project.write("rules/density.rul", '#include "nested/more.rul"\n')
    project.write("rules/setup.tcl", "source more.tcl\n")
    settings = {"drc.inputs.additional_drc_text": 'INCLUDE "rules/text.rul"\n', "lvs.my_setup": "rules/setup.tcl",
                "technology.deck_tech.my_rules": project.write("rules/mine.rul", "include picked.rul\n")}
    counts = {"density.rul": {"drc"}, "nested/more.rul": {"drc"}, "own.rul": {"drc"}, "text.rul": {"drc"},
              "../../pdk/k.rb": {"drc"}, "more.tcl": {"lvs"}, "picked.rul": {"drc", "lvs"}, "unused.rul": set()}
    for stage in ("par", "drc", "lvs"):
        for name, stages in counts.items():
            expected = {f"{stage}.collateral"} if stage in stages else set()
            assert project.changed(stage, f"rules/{name}", **settings) == expected, (stage, name)


def test_the_rule_text_of_the_technology_brings_its_files(project, monkeypatch) -> None:
    monkeypatch.setenv("MY_RULES", str(project.work / "rules"))
    project.write("rules/tech.rul", "include more.rul\n")
    project.write("rules/more.rul")
    project.tech(additional_drc_text='INCLUDE "$MY_RULES/tech.rul"\n')
    for stage, counts in (("drc", {"drc.collateral"}), ("lvs", set())):
        for name in ("rules/tech.rul", "rules/more.rul"):
            assert project.changed(stage, name) == counts, (stage, name)
    assert project.changed("drc", "rules/more.rul", **{"drc.inputs.additional_drc_text_mode": "manual"}) == set()


ROM = '''`include "defs.vh"
`include <angle.vh>
module dummy(input a, output b); user u(a); endmodule
module user(input a); rom #(.FILE("data/by_name.hex")) r(a); endmodule
module rom #(parameter FILE = "")(input a);
  reg [7:0] m [0:1];
  initial begin $readmemh("data/rom.hex", m); $readmemb ("bits", m); $readmemh(FILE, m); end
  initial begin $dumpfile("wave.vcd"); $fopen("log.txt"); $writememh("dump.hex", m); $display("done.txt %d", 1); end
endmodule
'''


@pytest.mark.parametrize("rtl_fingerprint, header", [("bytes:00", {"synthesis.collateral"}), ("00", set())])
def test_rtl_brings_its_headers_without_slang_and_its_memory_files_always(project, rtl_fingerprint, header) -> None:
    project.write("src/top.v", ROM)
    project.write("src/defs.vh", '`include "inner/more.vh"\n')
    headers = ("src/defs.vh", "src/inner/more.vh", "src/angle.vh")
    memories = ("data/rom.hex", "data/by_name.hex", "src/bits")
    written = ("wave.vcd", "log.txt", "dump.hex", "done.txt")
    for name in headers[1:] + memories + written:
        project.write(name)
    settings = {"vlsi.rtl_fingerprint_sha256": rtl_fingerprint}
    for names, counts in ((headers, header), (memories, {"synthesis.collateral"}), (written, set())):
        for name in names:
            assert project.changed("syn", name, **settings) == counts, name
    for name in headers + memories:
        assert project.changed("par", name, **settings) == set(), name


def test_a_stage_that_reads_the_rtl_itself_counts_its_memory_files(project) -> None:
    project.write("src/top.v", TOP + 'module rom(input a); reg m [0:1]; initial $readmemh("rom.hex", m); endmodule\n')
    project.write("src/rom.hex")
    settings = {"par.inputs.input_files": [str(project.work / "src" / "top.v")]}
    assert project.changed("par", "src/rom.hex", **settings) == {"par.collateral"}


def test_headers_in_an_include_dir_are_counted_once(project, monkeypatch) -> None:
    project.write("src/top.v", '`include "defs.vh"\n`include "table.txt"\n' + TOP)
    project.write("inc/defs.vh")
    project.write("inc/table.txt")
    real = fingerprints.stage_fingerprints
    monkeypatch.setattr(fingerprints, "stage_fingerprints", lambda *args: real(*args, rtl_include_dirs=["inc"]))
    settings = {"vlsi.rtl_fingerprint_sha256": "bytes:00", "synthesis.inputs.include_dirs": ["inc"]}
    assert project.changed("syn", "inc/defs.vh", **settings) == {"vlsi.collateral"}
    assert project.changed("syn", "inc/table.txt", **settings) == {"synthesis.collateral"}


def test_a_pipe_and_a_huge_file_are_never_opened(project, monkeypatch) -> None:
    def checked(path, *args, **kwargs):
        assert os.path.isfile(path) and os.path.getsize(path) <= 20000, path
        return open(path, *args, **kwargs)

    monkeypatch.setattr(fingerprints, "CONTENT_HASH_LIMIT", 20000)
    monkeypatch.setattr(fingerprints, "open", checked, raising=False)
    names = [f"src/{kind}.{suffix}" for kind in ("pipe", "huge") for suffix in ("v", "vh", "sdc", "rul")]
    for name in names:
        if "pipe" in name:
            os.mkfifo(str(project.work / name))
        else:
            project.write(name, "// huge\n" * 5000)
    outer = project.write("src/outer.sdc", "source src/pipe.sdc\nsource src/huge.sdc\n")
    project.write("src/top.v", '`include "pipe.vh"\n`include "huge.vh"\n' + TOP)
    project.write(DECKS["drc"], "".join(f'INCLUDE "{project.work}/src/{kind}.rul"\n' for kind in ("pipe", "huge")))
    settings = {"synthesis.inputs.input_files": ["src/top.v", *names[::4]], "vlsi.rtl_fingerprint_sha256": "bytes:00",
                "vlsi.inputs.custom_sdc_files": [outer, *names[2::4]], "drc.my_rules": names[3::4]}
    for stage in STAGES:
        assert project.fingerprints(stage, **settings) == project.fingerprints(stage, **settings)


def test_hook_code_brings_the_files_that_it_reads_and_not_the_ones_it_writes(project, monkeypatch) -> None:
    def path(name):
        return f"{project.hooks_name}/{name}" if name.startswith("beside/") else name

    monkeypatch.setenv("CHIP_FILES", str(project.work / "files"))
    for name in READ_BY_THE_HOOK + WRITTEN_BY_THE_HOOK + ("build/par-rundir/plain.txt",):
        project.write(path(name))
    project.write("tcl/hook_outer.tcl", "source [file dirname [info script]]/hook_inner.tcl\n")
    monkeypatch.setenv("CHIP_SCRIPT", project.write("tcl/chip_script.tcl", "source tcl/chip_script_inner.tcl\n"))
    monkeypatch.setenv("CHIP_OUTPUT", "reports/chip_output.tcl")
    settings = {"my.held_folder": "held"}
    read, written = [*map(path, READ_BY_THE_HOOK)], [*WRITTEN_BY_THE_HOOK, "build/par-rundir/plain.txt"]
    counts = {**{name: {"par.hooks"} for name in read}, **{name: set() for name in written}}
    assert project.counted("par", read + written, **settings) == counts
    counts = {name: {"drc.hooks"} if name == "tcl/at_load.txt" else set() for name in read}
    assert project.counted("drc", read, **settings) == counts
    assert project.changed("par", read[0], **settings) == {"par.hooks"}
    assert project.changed("par", written[0], **settings) == set()


@pytest.mark.skipif(not hasattr(fingerprints, "EnvReads"), reason="Environment variables do not count.")
def test_a_variable_in_a_script_behind_a_script_of_a_hook_counts(project, monkeypatch) -> None:
    project.write("tcl/hook_outer.tcl", "source [file dirname [info script]]/hook_inner.tcl\n")
    project.write("tcl/hook_inner.tcl", "set width $env(CHIP_WIDTH)\n")
    found = []
    for width in ("4", "8"):
        monkeypatch.setenv("CHIP_WIDTH", width)
        found.append(project.fingerprints("par"))
    assert found[0] != found[1]


STEPS = """import glob
import os
import shutil
import subprocess
from pathlib import Path

from hammer.vlsi import HammerTool

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = Path(__file__).resolve().parent.parent
TCL, STEMS, TABLE = "tcl", ["none", "stem"], {"one": "none", "two": "stem"}
REPORT = str(ROOT / "reports" / "constant.txt")
OTHERS = []
for OTHER in ("first", "last"):
    OTHERS.append(OTHER)


class Files:
    folder = "tcl"
    name = "stem.tcl"

    def __init__(self):
        self.report = os.path.join("reports", "field.txt")

    def path(self, name):
        return os.path.join(self.folder, name)


class Table:
    def __init__(self, path):
        self.path = path

    def add(self, text):
        with open(self.path, "a") as f:
            f.write(text)


def beside(name):
    return os.path.join(HERE, "tcl", name)


def source(x, name):
    x.append(f"source ../../tcl/{name}.tcl")


def fill(x, src, dst):
    with open(src) as f:
        text = f.read()
    with open(os.path.join(x.run_dir, dst), "w") as f:
        f.write(text.replace("@W@", "4"))


def save(path):
    with open(path, "w") as f:
        f.write("done")
"""
# In these steps of a hook a # stands for a name that no other step has.
READING_STEPS = {
    'for i in range(3):\n    x.append(f"source ../../#/s{i:02}.tcl")': "#/s02.tcl",
    'for i in range(3):\n    x.append("source ../../#/s%02i.tcl" % i)': "#/s02.tcl",
    'from xml.etree import ElementTree\np = os.path.join(HERE, "tcl", "#.xml")\nif x.get_setting("my.fast", 0):\n'
    '    save(p)\nx.append(ElementTree.parse(p).getroot().text)': "HOOKS/tcl/#.xml",
    'import linecache\np = os.path.join(HERE, "tcl", "#.txt")\nif x.get_setting("my.fast", 0):\n    save(p)\n'
    'x.append(linecache.getline(p, 1))': "HOOKS/tcl/#.txt",
    'p = os.path.join(HERE, "tcl", "#.txt")\nif not os.path.exists(p):\n    save(p)\n'
    'subprocess.run(["cat"] + [p])': "HOOKS/tcl/#.txt",
    'p = os.path.join(HERE, "tcl", "#.txt")\nif not os.path.exists(p):\n    save(p)\ncmd = ["cat"]\n'
    'cmd.append(p)\nsubprocess.run(cmd)': "HOOKS/tcl/#.txt",
    'p = os.path.join(HERE, "tcl", "#.txt")\nPath(p).touch()\nsubprocess.run(["cat", p])': "HOOKS/tcl/#.txt",
    'p = os.path.join(HERE, "tcl", "#.txt")\nsubprocess.run(["touch", p])\nsubprocess.run(["cat", p])':
        "HOOKS/tcl/#.txt",
    'p = "tcl/#.tcl"\nif not os.path.exists(p):\n    with open(p, "w") as f:\n        f.write("none")\n'
    'x.append(f"source ../../{p}")': "tcl/#.tcl",
    'p = "tcl/#.tcl"\nif os.path.exists(p):\n    x.append(f"source ../../{p}")\nelse:\n'
    '    Path(p).write_text("none")': "tcl/#.tcl",
    'p = os.path.join(HERE, "tcl", "#.tcl")\nassert os.path.exists(p), f"report template {p} is missing"\n'
    'x.append(f"source {p}")': "HOOKS/tcl/#.tcl",
    'x.append("Report template ../../tcl/#.tcl")': "tcl/#.tcl",
    'subprocess.run(["unzip", "-o", "tcl/#.zip", "-d", x.run_dir])': "tcl/#.zip",
    'subprocess.run("cd build; unzip -q -o ../tcl/#.zip", shell=True, cwd="tcl")': "tcl/#.zip",
    'subprocess.run("cat a.txt | grep -o [a-z] tcl/#.txt", shell=True)': "tcl/#.txt",
    'subprocess.run(["python3", "a.py", "--report", "tcl/#.txt"])': "tcl/#.txt",
    'subprocess.run(["python3", "a.py", "--report", os.path.join(HERE, "tcl", "#.txt")])': "HOOKS/tcl/#.txt",
    'x.append(open("reports/#.txt").read())': "reports/#.txt",
    'x.append("read_power_intent -cpf ../../tcl/#.cpf")': "tcl/#.cpf",
    'x.append("plan_design --outline ../../tcl/#.txt")': "tcl/#.txt",
    'subprocess.run(["tool", "-conf", "tcl/#.txt"])': "tcl/#.txt",
    'x.append("exec cp -t . ../../tcl/#.tcl")': "tcl/#.tcl",
    'subprocess.run(["cp", "-t", x.run_dir, "tcl/#.tcl"])': "tcl/#.tcl",
    'subprocess.run("cp a.txt b.txt && cat tcl/#.txt", shell=True)': "tcl/#.txt",
    'subprocess.run("ln -sf a.txt b.txt || cat tcl/#.txt", shell=True)': "tcl/#.txt",
    'x.append("<layout>../../tcl/#.txt</layout>")': "tcl/#.txt",
    'x.append("layout => ../../tcl/#.txt")': "tcl/#.txt",
    'x.append("report_template = ../../tcl/#.txt")': "tcl/#.txt",
    'p = os.path.join(HERE, "tcl", "#.txt")\nif not os.path.exists(p):\n    save(p)\nsubprocess.run(["cat", p])':
        "HOOKS/tcl/#.txt",
    'p = os.path.join(HERE, "tcl", "#.txt")\nif not os.path.exists(p):\n    save(p)\ncmd = ["cat", p]\n'
    'subprocess.run(cmd)': "HOOKS/tcl/#.txt",
    'for i in range(3):\n    x.append(f"source ../../#/s{i:02d}.tcl")': "#/s02.tcl",
    'for i in range(3):\n    x.append("source ../../#/s%02d.tcl" % i)': "#/s02.tcl",
    'for i in range(3):\n    x.append("source ../../#/s{:02d}.tcl".format(i))': "#/s02.tcl",
    'for i in range(3):\n    x.append("source ../../#/s" + str(i).zfill(2) + ".tcl")': "#/s02.tcl",
    'def every(*names):\n    for n in names:\n        x.append(f"source ../../tcl/{n}.tcl")\nevery("none", "#")':
        "tcl/#.tcl",
    'for name in OTHERS:\n    x.append(f"source ../../#/{name}.tcl")': "#/last.tcl",
    'x.append(f"source ../../#/{OTHER}.tcl")': "#/last.tcl",
    'x.append(open("tcl/" + "a/b/#.tcl".split("/")[-1]).read())': "tcl/#.tcl",
    'd = "tcl"\nx.append(open(os.path.join(d, "#.tcl")).read())': "tcl/#.tcl",
    'top = "../.."\nd = top + "/tcl"\nx.append(f"source {d}/#.tcl")': "tcl/#.tcl",
    'x.append((Path(TCL) / "#.tcl").read_text())': "tcl/#.tcl",
    'x.append(f"source {HERE}/tcl/#.tcl")': "HOOKS/tcl/#.tcl",
    'x.append(f"source {ROOT / \'tcl\' / \'#.tcl\'}")': "tcl/#.tcl",
    'x.append("source " + os.path.join(HERE, "..", "tcl", "#.tcl"))': "tcl/#.tcl",
    'for t in ["none", "#"]:\n    x.append(f"source ../../tcl/{t}.tcl")': "tcl/#.tcl",
    'for i, (a, b) in enumerate([("one", "none"), ("two", "#")]):\n    x.append(f"source ../../tcl/{b}.tcl")':
        "tcl/#.tcl",
    'for t in STEMS:\n    x.append(f"source ../../#/{t}.tcl")': "#/stem.tcl",
    'for key, name in TABLE.items():\n    x.append(f"source ../../#/{name}.tcl")': "#/stem.tcl",
    'x.append(f"source ../../#/{TABLE[\'two\']}.tcl")': "#/stem.tcl",
    'x.append("\\n".join(f"source ../../#/{t}.tcl" for t in STEMS))': "#/stem.tcl",
    'x.append("source " + beside("#.tcl"))': "HOOKS/tcl/#.tcl",
    'text = open(beside("#.tcl")).read()\nopen(beside("#_new.tcl"), "w").write(text)': "HOOKS/tcl/#.tcl",
    'from importlib import resources\nx.append((resources.files(__package__) / "tcl" / "#.tcl").read_text())':
        "HOOKS/tcl/#.tcl",
    'import importlib\nkind = "#"\nx.append(importlib.import_module(f"{__package__}.{kind}").TEXT)': "HOOKS/#.py",
    'x.append(open(Files().path("#.tcl")).read())': "tcl/#.tcl",
    'x.append(open(os.path.join("#", Files.name)).read())': "#/stem.tcl",
    'near = lambda name: os.path.join(HERE, "tcl", name)\nx.append("source " + near("#.tcl"))': "HOOKS/tcl/#.tcl",
    'names = ["none"]\nnames.append("#")\nfor n in names:\n    x.append(f"source ../../tcl/{n}.tcl")': "tcl/#.tcl",
    'names = ["none"]\nnames.extend(["#"])\nfor n in names:\n    x.append(f"source ../../tcl/{n}.tcl")': "tcl/#.tcl",
    'for n in STEMS + ["#"]:\n    x.append(f"source ../../tcl/{n}.tcl")': "tcl/#.tcl",
    'STEMS.append("other")\nfor n in STEMS:\n    x.append(f"source ../../#/{n}.tcl")': "#/stem.tcl",
    'global STEMS\nSTEMS += ["other"]\nfor n in STEMS:\n    x.append(f"source ../../#/{n}.tcl")': "#/stem.tcl",
    'more = ["#"]\nfor n in [*more, "none"]:\n    x.append(f"source ../../tcl/{n}.tcl")': "tcl/#.tcl",
    'parts = ["tcl", "#.tcl"]\nx.append("source " + os.path.join("..", "..", *parts))': "tcl/#.tcl",
    'p = "../../tcl/"\np += "#.tcl"\nx.append("source " + p)': "tcl/#.tcl",
    'for d, n in zip(["none", "tcl"], ["none", "#"]):\n    x.append(f"source ../../{d}/{n}.tcl")': "tcl/#.tcl",
    'for i in range(4):\n    x.append(f"source ../../#/s{i}.tcl")': "#/s3.tcl",
    'source(x, "#")': "tcl/#.tcl",
    'fill(x, "tcl/#.tcl", "#.tcl")\nx.append("source #.tcl")': "tcl/#.tcl",
    'for t in x.get_setting("my.stems"):\n    x.append(f"source ../../#/{t}.tcl")': "#/stem.tcl",
    'x.append(f"source ../../#/{x.get_setting(\'my.stem\')}.tcl")': "#/stem.tcl",
    'x.append(open(os.path.join(os.environ.get("CHIP_NONE", "tcl"), "#.tcl")).read())': "tcl/#.tcl",
    'x.append("source " + os.environ["CHIP_#"])': "tcl/#.tcl",
    'x.append(open(os.getenv("CHIP_#", "none")).read())': "tcl/#.txt",
    'x.append("source $env(CHIP_#)")': "tcl/#.tcl",
    'x.append(os.path.expandvars("source ${CHIP_#}"))': "tcl/#.tcl",
    'env = os.environ.copy()\nx.append(open(env["CHIP_#"]).read())': "tcl/#.txt",
    'for name in ("CHIP_NONE", "CHIP_#"):\n    x.append("source " + os.environ.get(name, ""))': "tcl/#.tcl",
    'plan = os.environ["CHIP_#"]\ntext = open(plan).read()\nopen(plan + ".out", "w").write(text)': "tcl/#.txt",
    'plan = os.environ["CHIP_#"]\ntext = open(plan).read()\n'
    'with open(os.path.join(x.run_dir, os.path.basename(plan)), "w") as f:\n    f.write(text)': "tcl/#.txt",
    'x.append("source " + os.path.join(x.run_dir, "..", "..", "tcl", "#.tcl"))': "tcl/#.tcl",
    'x.append(f"source ../../#/{x.top_module}.tcl")': "#/dummy.tcl",
    't = "#" if x.get_setting("my.fast", 0) else "none"\nx.append(f"source ../../tcl/{t}.tcl")': "tcl/#.tcl",
    'if x.get_setting("my.fast", 0):\n    t = "#"\nelse:\n    t = "none"\nx.append(f"source ../../tcl/{t}.tcl")':
        "tcl/#.tcl",
    'x.append("set d ../../tcl")\nx.append("source $d/#.tcl")': "tcl/#.tcl",
    'x.append("set d ../../tcl")\nx.append("source ${d}/#.tcl")': "tcl/#.tcl",
    'x.append("source ../../tcl/@.tcl".replace("@", "#"))': "tcl/#.tcl",
    'x.append(str(Path(__file__).with_name("tcl") / Path("#.tcl").with_suffix(".sdc")))': "HOOKS/tcl/#.sdc",
    'x.append((Path(__file__).resolve().parents[2] / "elsewhere" / (Path("a/#.txt").stem + ".tcl")).read_text())':
        "../elsewhere/#.tcl",
    'x.append("write_stream -map_file ../../tcl/#.map -merge {../../tcl/a.gds} ../../reports/#.gds")': "tcl/#.map",
    'x.append("write_stream ../../reports/#.gds -merge {../../tcl/#.gds}")': "tcl/#.gds",
    'x.append("redirect ../../reports/#.rpt {source ../../tcl/#.tcl}")': "tcl/#.tcl",
    'x.append("if {$a > 5} {report_timing > a.rpt} else {source ../../tcl/#.tcl}")': "tcl/#.tcl",
    'x.append("exec cp ../../tcl/#.tcl #.tcl")': "tcl/#.tcl",
    'subprocess.run(["cp", "tcl/#.tcl", x.run_dir])': "tcl/#.tcl",
    'subprocess.run(["python3", "tcl/#.py", "-o", "reports/#.v"])': "tcl/#.py",
    'subprocess.run(["python3", "#.py"], cwd="tcl")': "tcl/#.py",
    'cmd = ["./#.sh"]\ncmd += ["-v"]\nx.run_executable(cmd, cwd=str(ROOT / "tcl"))': "tcl/#.sh",
    'shutil.copy("#.tcl", os.path.join(x.run_dir, "#.tcl"))\nx.append("source #.tcl")': "#.tcl",
    'path = "tcl/#.tcl"\ntext = open(path).read()\npath = "reports/#.tcl"\nopen(path, "w").write(text)': "tcl/#.tcl",
    'p = "reports/#.tcl"\nopen(p, "w").write("done")\np = "tcl/#.tcl"\nx.append(open(p).read())': "tcl/#.tcl",
    'text = open("#.tcl").read()\nwith open(os.path.join("reports", "#.tcl"), "w") as f:\n    f.write(text)\n'
    'x.append("source ../../reports/#.tcl")': "#.tcl",
    'text = open("#.tcl").read()\n'
    'with open(os.path.join(os.path.dirname(x.new_file()), "#.tcl"), "w") as f:\n    f.write(text)': "#.tcl",
    'with Path("tcl/#.tcl").open("r") as f:\n    x.append(f.read())': "tcl/#.tcl",
    'p = os.path.join(HERE, "tcl", "#.tcl")\nif not os.path.exists(p):\n    save(p)\nx.append(f"source {p}")':
        "HOOKS/tcl/#.tcl",
    'p = os.path.join(HERE, "tcl", "#.tcl")\nif not os.path.exists(p):\n    save(p)\nshutil.copy(p, x.run_dir)':
        "HOOKS/tcl/#.tcl",
    'p = os.path.join(HERE, "tcl", "#.txt")\ntext = open(p).read()\nopen(p, "w").write(text + "done")':
        "HOOKS/tcl/#.txt",
    'print("Reading tcl/#.tcl")\nx.append(open("tcl/#.tcl").read())': "tcl/#.tcl",
    'x.append(open("tcl/#[1].tcl").read())': "tcl/#[1].tcl",
    'for f in os.listdir("#[1]"):\n    x.append(open(os.path.join("#[1]", f)).read())': "#[1]/stem.tcl",
    'with open(x.run_dir + "/#.tcl", "w") as f:\n    print("source ../../tcl/#.tcl", file=f)': "tcl/#.tcl",
    'f = open(x.run_dir + "/#.f", "w")\nf.write(str(ROOT / "tcl" / "#.v"))': "tcl/#.v",
    'import io\nf = io.StringIO()\nf.write(str(ROOT / "tcl" / "#.v"))\nx.append(f.getvalue())': "tcl/#.v",
    'text = x.new_text()\ntext.write("source ../../tcl/#.tcl")': "tcl/#.tcl",
    'x.converter().write_lef("tcl/#.gds", "reports/#.lef")': "tcl/#.gds",
    'for f in sorted(glob.glob("#/*.tcl")):\n    x.append(open(f).read())': "#/stem.tcl",
    'for f in (ROOT / "#").glob("*.tcl"):\n    x.append(f"source {f}")': "#/stem.tcl",
    'for f in Path("#").rglob("*.tcl"):\n    x.append(f"source {f}")': "#/deep/stem.tcl",
    'for f in os.listdir("#"):\n    x.append(open(os.path.join("#", f)).read())': "#/stem.tcl",
    'for folder, _, names in os.walk("#"):\n    x.append(folder)': "#/deep/stem.tcl",
    'shutil.copytree("#", os.path.join(x.run_dir, "#"))': "#/deep/stem.tcl",
}
WRITING_STEPS = {
    'subprocess.run(\'cp a.v "reports/#.v"\', shell=True)': "reports/#.v",
    'Table("reports/#.v").add("done")': "reports/#.v",
    'import time\nsave(f"tcl/#_{time.time()}.v")\nx.append(str(os.listdir("tcl")))': "tcl/#_1.v",
    'import time\nPath(f"tcl/run_{time.time()}/#.v").write_text("done")\nx.append(str(glob.glob("tcl/*/#.v")))':
        "tcl/run_1/#.v",
    'for f in glob.glob("#/reports/*.rpt"):\n    x.append(f)': "#/reports/area.rpt",
    'p = "reports/#.json"\ntext = open(p).read() if os.path.exists(p) else ""\nopen(p, "w").write(text + "done")':
        "reports/#.json",
    'subprocess.run(["python3", "a.py", "reports/#.html"])': "reports/#.html",
    'subprocess.run(["python3", "a.py", "--report", os.path.join(HERE, "reports", "#.html")])': "HOOKS/reports/#.html",
    'subprocess.run("python3 a.py --table reports/#.csv", shell=True)': "reports/#.csv",
    'x.append("exec python3 a.py --report ../../reports/#.txt")': "reports/#.txt",
    'import sqlite3\nsqlite3.connect("reports/#.db").close()': "reports/#.db",
    'x.append("check_design --output ../../reports/#.txt")': "reports/#.txt",
    'subprocess.run(["tool", "--output", "reports/#.txt"])': "reports/#.txt",
    'subprocess.run(["tool", "--report-file", "reports/#.txt"])': "reports/#.txt",
    'with open("reports/#.yml", "w") as f:\n    f.write("1")\nsubprocess.run(["cat", "reports/#.yml"])':
        "reports/#.yml",
    'p = os.path.join(HERE, "#.gds")\nif os.path.exists(p):\n    os.remove(p)\n'
    'subprocess.run(["tool", "-o", p])\nsubprocess.run(["cat", p])': "HOOKS/#.gds",
    'subprocess.run("tool | tee -a reports/#.txt", shell=True)': "reports/#.txt",
    'subprocess.run("install -m 644 a.txt reports/#.txt", shell=True)': "reports/#.txt",
    'subprocess.run(["install", "-m", "644", "a.txt", "reports/#.txt"])': "reports/#.txt",
    'subprocess.run("dd if=a.gds of=reports/#.gds", shell=True)': "reports/#.gds",
    'subprocess.run("cp a.txt reports/#.txt || true", shell=True)': "reports/#.txt",
    'subprocess.run("cp a.txt reports/#.txt && cp a.txt b.txt", shell=True)': "reports/#.txt",
    'subprocess.run("python3 -m zipfile -c reports/#.zip a.txt", shell=True)': "reports/#.zip",
    'subprocess.run("tar -C build -czf reports/#.tgz .", shell=True)': "reports/#.tgz",
    'subprocess.run("tar --create --gzip --file reports/#.tgz .", shell=True)': "reports/#.tgz",
    'subprocess.run(["tar", "--create", "--gzip", "--file", "reports/#.tgz", "."])': "reports/#.tgz",
    'subprocess.run(["touch", "reports/#.done"])': "reports/#.done",
    'os.symlink(os.path.join(x.run_dir, "a.gds"), "reports/#.gds")': "reports/#.gds",
    'd = "reports"\nwith open(os.path.join(d, "#.txt"), "w") as f:\n    f.write("done")': "reports/#.txt",
    '(ROOT / "reports" / "#.txt").write_text("done")': "reports/#.txt",
    'p = ROOT / "reports" / "#.txt"\np.parent.mkdir(exist_ok=True)\nwith p.open("w") as f:\n    f.write("done")':
        "reports/#.txt",
    'save(os.path.join("reports", "#.txt"))': "reports/#.txt",
    'save(os.path.join(HERE, "reports", "#.txt"))': "HOOKS/reports/#.txt",
    'save(REPORT)': "reports/constant.txt",
    'for k in ("area", "power"):\n    x.append(f"report_{k} > ../../reports/#_{k}.rpt")': "reports/#_power.rpt",
    'for k in ("area", "power"):\n    save(f"reports/#_{k}.txt")': "reports/#_power.txt",
    'save(Files().report)': "reports/field.txt",
    'shutil.copy(os.path.join(x.run_dir, "a.gds"), os.path.join(x.get_setting("my.reports"), "#.gds"))':
        "reports/#.gds",
    'for n in ("#.gds", "#.lef"):\n    shutil.copy(os.path.join(x.run_dir, n), os.path.join("reports", n))':
        "reports/#.lef",
    'fill(x, "tcl/none.tcl", "../../reports/#.tcl")\nx.append("source ../../reports/#.tcl")': "reports/#.tcl",
    'with open(os.path.join("reports", "#.tcl"), "w") as f:\n    f.write(open("tcl/none.tcl").read())\n'
    'x.append("source ../../reports/#.tcl")': "reports/#.tcl",
    'p = Path("reports") / "#.txt"\np.write_text("done")\nx.append(p.read_text())': "reports/#.txt",
    'open("reports/#.new", "w").write("done")\nos.replace("reports/#.new", "reports/#.txt")': "reports/#.txt",
    'Path("reports/#.new").rename("reports/#.txt")': "reports/#.txt",
    'os.remove("reports/#.txt")': "reports/#.txt",
    'out: str = os.environ.get("CHIP_#") or "none"\nwith open(out, "w") as f:\n    f.write("done")': "reports/#.txt",
    'Path(os.environ["CHIP_#"]).write_text("done")': "reports/#.txt",
    'shutil.copy(os.path.join(x.run_dir, "a.gds"), os.environ["CHIP_#"])': "reports/#.gds",
    'x.append("report_area > " + os.environ["CHIP_#"])': "reports/#.txt",
    'x.append(f"write_sdc {os.environ[\'CHIP_#\']}")': "reports/#.sdc",
    'x.append("check_design -out_file $env(CHIP_#)")': "reports/#.txt",
    'x.append("report_area > $env(CHIP_REPORTS)/#.txt")': "reports/#.txt",
    'x.append("set d ../../reports")\nx.append("report_area > $d/#.txt")': "reports/#.txt",
    'x.append("redirect -file ../../reports/#.txt {report_timing}")': "reports/#.txt",
    'x.append("check_design -out_file ../../reports/#.txt")': "reports/#.txt",
    'x.append("time_design -report_dir ../../reports/#.dir")': "reports/#.dir",
    'x.append("saveDesign ../../reports/#.enc")': "reports/#.enc",
    'x.append("exec cp area.rpt ../../reports/#.rpt")': "reports/#.rpt",
    'x.append("file copy -force area.rpt ../../reports/#.rpt")': "reports/#.rpt",
    'subprocess.run(["cp", "area.rpt", "reports/#.rpt"])': "reports/#.rpt",
    'subprocess.run(["tool", "-o", "reports/#.v", "in.v"])': "reports/#.v",
    'subprocess.run(["cp", "a.v", "#.v"], cwd="reports")\nx.append("source ../../reports/#.v")': "reports/#.v",
    'subprocess.run(["tar", "-czf", "reports/#.tgz", x.run_dir])': "reports/#.tgz",
    'subprocess.run("tar -czf reports/#.tgz . && tool > reports/#.txt", shell=True)': "reports/#.tgz",
    'x.write_contents_to_path("done", "reports/#.txt")': "reports/#.txt",
    'mode = "a"\nprint("done", file=open("reports/#.txt", mode, encoding="utf8"))': "reports/#.txt",
    'out = "reports/"\nout += "#.txt"\nopen(out, "w").write("done")': "reports/#.txt",
    'x.new_table().savez("reports/#.npz")': "reports/#.npz",
    'x.new_table().to_csv("reports/#.csv", float_format="%.3f")': "reports/#.csv",
    'library = x.new_library()\nlibrary.write_gds(outfile="reports/#.gds", unit=1.5e-6)': "reports/#.gds",
    'layout = x.new_layout()\nlayout.write("reports/#.gds")': "reports/#.gds",
    'with open(os.path.join(x.new_folder(), "#.txt"), "w") as f:\n    f.write("done")': "#.txt",
    '"""Fills reports/#.txt for others."""': "reports/#.txt",
    'x.logger.info("See reports/#.txt")': "reports/#.txt",
    'if x.get_setting("my.fast", 0):\n    raise ValueError("See reports/#.txt")': "reports/#.txt",
    'for f in os.listdir(x.run_dir):\n    x.append(f)': "build/par-rundir/#.txt",
    'for f in glob.glob("build/*/*.rpt"):\n    x.append(f)': "build/lvs-rundir/#.rpt",
    'for f in glob.glob("*/*.rpt"):\n    x.append(f)': "build/#.rpt",
    'for f in os.listdir("tcl"):\n    x.append(f)': "tcl/#.tcl~",
    'for f in glob.glob("*.log"):\n    x.append(f)': "#.log",
    'x.append("puts {See ../../#.log}")': "#.log",
    'for f in Path("..").rglob("*.tcl"):\n    x.append(f)': "../elsewhere/#.tcl",
    'import importlib\nkind = "#"\nx.append(importlib.import_module(kind + "_lib").TEXT)': "site-packages/#_lib.py",
}


@pytest.mark.parametrize("steps, counts", [(READING_STEPS, {"par.hooks"}), (WRITING_STEPS, set())])
def test_the_usual_ways_to_read_a_file_count_and_the_usual_ways_to_write_one_do_not(project, monkeypatch, steps,
                                                                                  counts) -> None:
    code, files = STEPS, {}
    for i, (step, name) in enumerate(steps.items()):
        lines = "\n    ".join(step.replace("#", f"step{i}").splitlines())
        code += f"\n\ndef step{i}(x):\n    {lines}\n"
        files[step] = name.replace("#", f"step{i}").replace("HOOKS", project.hooks_name)
    calls = "\n    ".join(f"step{i}(x)" for i in range(len(steps)))
    project.write(f"{project.hooks_name}/par_hooks.py",
                  f"{code}\n\ndef par_plan(x: HammerTool) -> bool:\n    {calls}\n    return True\n")
    for i, name in enumerate(files.values()):
        monkeypatch.setenv(f"CHIP_step{i}", name)
    monkeypatch.setenv("CHIP_REPORTS", str(project.work / "reports"))
    monkeypatch.delenv("CHIP_NONE", raising=False)
    monkeypatch.syspath_prepend(str(project.work / "site-packages"))
    settings = {"my.stem": "stem", "my.stems": ["none", "stem"], "my.reports": "reports",
                "par.inputs.top_module": "dummy"}
    for name in ("tcl/none.tcl", *files.values()):
        project.write(name)
    counted = project.counted("par", files.values(), **settings)
    assert {step: counted[name] for step, name in files.items()} == {step: counts for step in steps}


def test_a_hook_folder_that_is_a_link_finds_the_files_beside_the_link(project) -> None:
    shutil.move(str(project.work / project.hooks_name), str(project.tmp / "shared"))
    (project.work / project.hooks_name).symlink_to(project.tmp / "shared")
    project.write(f"{project.hooks_name}/par_hooks.py", STEPS + """

def par_plan(x: HammerTool) -> bool:
    x.append((Path(__file__).parent.parent / "tcl" / "a.tcl").read_text())
    x.append("source " + os.path.join(HERE, "tcl", "b.tcl"))
    x.append((Path(__file__).resolve().parent.parent / "tcl" / "c.tcl").read_text())
    return True
""")
    for name in ("tcl/a.tcl", f"{project.hooks_name}/tcl/b.tcl", "../tcl/c.tcl"):
        project.write(name)
        assert project.changed("par", name) == {"par.hooks"}, name


def test_a_relative_setting_for_a_file_that_hook_code_writes_does_not_count(project) -> None:
    code = STEPS + """

def par_plan(x: HammerTool) -> bool:
    shutil.copy(os.path.join(x.run_dir, "top.gds"), x.get_setting("my.gds"))
    x.append("report_area > " + x.get_setting("par.my_report"))
    x.append("source " + x.get_setting("my.plan"))
    return True
"""
    project.write(f"{project.hooks_name}/par_hooks.py", code)
    settings = {"my.gds": "out/top.gds", "par.my_report": "../../out/area.rpt", "my.plan": "../../tcl/plan.tcl"}
    for name in ("out/top.gds", "out/area.rpt", "tcl/plan.tcl"):
        project.write(name)
    for stage in STAGES:
        assert project.changed(stage, "out/top.gds", **settings) == set(), stage
        assert project.changed(stage, "out/area.rpt", **settings) == set(), stage
        counts = project.changed(stage, "tcl/plan.tcl", **settings)
        assert f"{fingerprints.FINGERPRINT_STAGES[stage]}.collateral" in counts, stage


def test_an_edit_of_the_hook_module_that_the_stage_does_not_use_adds_nothing(project) -> None:
    text = (project.work / project.driver_name).with_suffix(".py").read_text()
    project.write(f"{project.driver_name}.py", text.replace("import par_plan", "import drc_plan, par_plan") + """
    def get_extra_drc_hooks(self):
        return [HammerTool.make_persistent_hook(drc_plan)]
""")
    code = STEPS + """

def drc_plan(x: HammerTool) -> bool:
    return True


def par_plan(x: HammerTool) -> bool:
    x.append((Path(__file__).resolve().parent / "plan.tcl").read_text())
    x.append(str(glob.glob(os.path.join(os.path.dirname(__file__), "*.py"))))
    return True
"""
    module = f"{project.hooks_name}/par_hooks.py"
    project.write(module, code)
    before = project.fingerprints("par")
    project.write(module, code.replace("return True", "return bool(x)", 1) + "\n# a comment\n")
    for name in (project.driver_name, f"{project.hooks_name}.par_hooks"):
        sys.modules.pop(name, None)
    assert project.fingerprints("par") == before


def test_a_text_that_nests_or_grows_without_end_is_read_quickly(project) -> None:
    variables = {}
    lookup = fingerprints.NameLookup([str(project.work)])
    lookup.names("set v ab/c.d\n" + "set v $v$v\n" * 20 + "[" * 50000 + "]" * 50000, variables)
    assert len(variables["v"]) <= 100000


def test_hook_code_that_makes_a_lot_of_texts_is_read_quickly(project, monkeypatch) -> None:
    sizes, names = [], fingerprints.NameLookup.names

    def noted(lookup, text, *variables):
        sizes.append(len(text))
        return names(lookup, text, *variables)

    monkeypatch.setattr(fingerprints.NameLookup, "names", noted)
    functions = "".join(f"def f{i}(a):\n    return " + " + ".join(f"f{(i * 7 + j) % 60}(a + '/b')" for j in range(9))
                        + "\n\n\n" for i in range(60))
    grown = "    text = 'a.b'\n" + "    text = text + text\n" * 24 + "    x.append(text)\n"
    many = f"    for n in {list(range(1000))}:\n" + "        x.append(f'a{n}.tcl')\n" * 60
    project.write(f"{project.hooks_name}/par_hooks.py", STEPS + f'''

{functions}def par_plan(x: HammerTool) -> bool:
{grown}{many}    x.append("source " + f0("c"))
    x.append("source ../../tcl/plan.tcl")
    return True
''')
    project.write("tcl/plan.tcl")
    assert project.changed("par", "tcl/plan.tcl") == {"par.hooks"}
    assert max(sizes) < 2_000_000 and len(sizes) < 150_000


@pytest.mark.parametrize("call", ["configparser.ConfigParser()", "tarfile.open", "datetime.date"])
def test_a_big_module_of_the_project_takes_no_more_work_than_others(project, monkeypatch, call) -> None:
    """The project brings a copy of a big module, whose texts cannot all be worked out."""
    name = call.partition(".")[0]
    source = importlib.util.find_spec(name).origin
    shutil.copyfile(source, str(project.work / project.hooks_name / f"{name}_copy.py"))
    project.write(f"{project.hooks_name}/par_hooks.py", STEPS + f"""
from . import {name}_copy as {name}


def par_plan(x: HammerTool) -> bool:
    x.append(str({call}))
    for t in ("a", "b"):
        x.append(f"source ../../tcl/{{t}}.tcl")
    return True
""")
    work = []
    steps = hook_files._steps
    monkeypatch.setattr(hook_files, "_steps", lambda values: work.append(steps(values)) or work[-1])
    assert project.counted("par", ["tcl/b.tcl"]) == {"tcl/b.tcl": {"par.hooks"}}
    assert sum(work) < 6 * hook_files._MOST_WORK


def test_a_long_environment_changes_nothing_for_a_big_module(project, monkeypatch) -> None:
    uses = "".join(f"""

def use{i}(x):
    env = os.environ.copy()
    x.append(f"source ../../tcl/{{{i}}}.tcl")
""" for i in range(300))
    project.write(f"{project.hooks_name}/par_hooks.py", STEPS + uses + """

def par_plan(x: HammerTool) -> bool:
""" + "".join(f"    use{i}(x)\n" for i in range(300)) + "    return True\n")
    for i in range(300):
        project.write(f"tcl/{i}.tcl")
    before = project.fingerprints("par")
    for i in range(100):
        monkeypatch.setenv(f"SOME_VARIABLE_{i}", "x" * 200)
    assert project.fingerprints("par") == before


def test_a_setting_with_the_absolute_path_of_a_file_that_hook_code_writes_does_not_count(project) -> None:
    project.write(f"{project.hooks_name}/par_hooks.py", STEPS + """

def par_plan(x: HammerTool) -> bool:
    with open(x.get_setting("my.report"), "w") as f:
        f.write(open(x.get_setting("my.plan")).read())
    if x.get_setting("my.fast", 0):
        save(x.get_setting("my.default"))
    x.append(open(x.get_setting("my.default")).read())
    table = x.get_setting("my.table")
    text = open(table).read() if os.path.exists(table) else ""
    Table(table).add(text)
    return True
""")
    written = {f"my.{name}": f"reports/{name}.txt" for name in ("report", "table")}
    read = {f"my.{name}": f"tcl/{name}.txt" for name in ("plan", "default")}
    settings = {key: project.write(name) for key, name in {**written, **read}.items()}
    for stage in STAGES:
        found = project.counted(stage, [*written.values(), *read.values()], **settings)
        assert all(found[name] == set() for name in written.values()), (stage, found)
        assert all("vlsi.collateral" in found[name] for name in read.values()), (stage, found)


def test_a_relative_setting_counts_for_a_program_unless_it_names_a_report(project) -> None:
    project.write(f"{project.hooks_name}/par_hooks.py", STEPS + """

def par_plan(x: HammerTool) -> bool:
    subprocess.run(["python3", "a.py", x.get_setting("my.plan"), x.get_setting("my.page")])
    return True
""")
    names = {"my.plan": "tcl/plan.txt", "my.page": "reports/page.html"}
    for stage in STAGES:
        found = project.counted(stage, names.values(), **names)
        assert "vlsi.collateral" in found["tcl/plan.txt"] and found["reports/page.html"] == set(), (stage, found)


def test_the_files_that_hook_code_names_are_noted_for_the_whole_action(project, monkeypatch) -> None:
    """The note of a run leaves out the files that the stage's fingerprints hold."""
    memos, real = [], fingerprints.stage_fingerprints

    def noted(driver, *args):
        found = real(driver, *args)
        memos.append(fingerprints.action_memo(driver))
        return found
    monkeypatch.setattr(fingerprints, "stage_fingerprints", noted)
    project.write("tcl/hook_outer.tcl", "source [file dirname [info script]]/hook_inner.tcl\n")
    names = {project.write(f"tcl/{name}") for name in ("hook_inner.tcl", "typed.txt")}
    project.fingerprints("par")
    assert names | {str(project.work / "tcl" / "hook_outer.tcl")} <= set(memos[0])


def test_a_function_that_is_called_very_often_is_looked_up_once_for_each_call(project, monkeypatch) -> None:
    calls = "".join(f'    x.append(placed("t{i}", {i}))\n' for i in range(900))
    project.write(f"{project.hooks_name}/par_hooks.py", STEPS + f"""

def placed(name, y, side="r0"):
    return "source ../../tcl/" + name + ".tcl " + str(y) + side


def par_plan(x: HammerTool) -> bool:
{calls}    return True
""")
    looked_up, named = [], hook_files.HookCode._named
    monkeypatch.setattr(hook_files.HookCode, "_named", lambda code, call: looked_up.append(1) or named(code, call))
    assert project.counted("par", ["tcl/t1.tcl"]) == {"tcl/t1.tcl": {"par.hooks"}}
    assert len(looked_up) < 900 * 100


OWN_TOOL = """import os

from hammer.par.nop import NopPlaceAndRoute
from hammer.vlsi import HammerToolStep


class OwnPar(NopPlaceAndRoute):
    @property
    def steps(self):
        return self.make_steps_from_methods([self.plan])

    def plan(self) -> bool:
        self.plans = [open(os.path.join("tcl", f"{name}.tcl")).read() for name in ("none", "own_plan")]
        with open(self.get_setting("par.my_report"), "w") as f:
            f.write("done")
        with open(os.path.join("build", "own_note.txt")) as f:
            self.note = f.read()
        return True


tool = OwnPar
"""


def test_the_files_that_a_tool_of_the_project_reads_count_for_its_stage(project) -> None:
    package = f"own_par_{uuid.uuid4().hex[:8]}"
    project.write(f"../plugins/{package}/__init__.py", OWN_TOOL)
    project.write(f"../plugins/{package}/defaults.yml", "{}\n")
    settings = {"vlsi.core.par_tool": package, "par.my_report": "reports/own.rpt"}
    for name in ("tcl/none.tcl", "tcl/own_plan.tcl", "reports/own.rpt", "build/own_note.txt"):
        project.write(name)
    for stage in STAGES:
        counts = {"par.collateral"} if stage == "par" else set()
        assert project.changed(stage, "tcl/own_plan.tcl", **settings) == counts, stage
        assert project.changed(stage, "reports/own.rpt", **settings) == set(), stage
        assert project.changed(stage, "build/own_note.txt", **settings) == set(), stage


def test_hook_code_inside_the_hammer_package_brings_nothing_more(project, monkeypatch) -> None:
    project.write("../plugins/deck_tech/__init__.py", TECH + '\nNOTES = open("tcl/notes.txt").read()\n')
    names = ("tcl/typed.txt", "tcl/notes.txt")
    for name in names:
        project.write(name)
    for name in names:
        assert project.changed("par", name) == {"par.hooks"}, name
    monkeypatch.setattr(code_fingerprints, "_HAMMER", "")
    assert project.counted("par", names) == {name: set() for name in names}


def test_a_copy_of_the_project_gives_the_same_lines_for_files_named_by_an_absolute_path(project, monkeypatch) -> None:
    project.write("src/inner.sdc")
    outer = project.write("src/outer.sdc", f"source {project.work}/src/inner.sdc\n")
    mine = project.fingerprints("syn", **{"vlsi.inputs.custom_sdc_files": [outer]})
    copy = project.tmp / "copy"
    shutil.copytree(str(project.work), str(copy))
    monkeypatch.chdir(copy)
    monkeypatch.setattr(project, "obj", copy / "build")
    assert project.fingerprints("syn", **{"vlsi.inputs.custom_sdc_files": [str(copy / "src" / "outer.sdc")]}) == mine


@pytest.mark.parametrize("edited", ["src/defs.vh", "src/inner.sdc"])
def test_syn_runs_again_after_an_edit_and_is_skipped_otherwise(project, monkeypatch, edited) -> None:
    def no_slang(*args, **kwargs):
        raise rtl_check.SlangNotFound("no slang here")
    monkeypatch.setattr(rtl_check, "digest_units", no_slang)
    project.write("src/top.v", '`include "defs.vh"\n' + TOP)
    project.write("src/defs.vh", "`define W 1\n")
    project.write("src/inner.sdc")
    settings = {"vlsi.inputs.custom_sdc_files": [project.write("src/outer.sdc", "source src/inner.sdc\n")]}
    project.syn(**settings)
    assert "can skip syn" in project.syn(**settings)
    project.write(edited, "// another text\n")
    assert "can skip syn" not in project.syn(**settings)
    assert "can skip syn" in project.syn(**settings)
