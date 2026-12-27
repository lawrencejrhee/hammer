import errno
import json
import os
import shutil
import sys
import time
import uuid
from pathlib import Path
from typing import List

import pytest

from hammer.vlsi import HammerTool, pd_store, rtl_check
from tests.utils.mode_project import Project, age, settle
from tests.utils.program_flow import RESULT, RESULTS, ProgramFlow


@pytest.fixture
def flow(tmp_path, monkeypatch, capsys) -> ProgramFlow:
    return ProgramFlow(tmp_path / "design", monkeypatch, capsys)


def reasons(out: str, stage: str) -> List[str]:
    """What Hammer says about why an unchanged stage runs."""
    end = f"; running {stage}."
    return [line.split("] ", 1)[1][:-len(end)] for line in out.splitlines() if line.endswith(end)]


@pytest.mark.parametrize("stage", sorted(RESULT))
def test_a_stage_whose_result_is_deleted_or_emptied_runs_again(flow, stage) -> None:
    result = flow.result(stage)
    assert flow.run(stage)[0] == 1
    for spoil in (result.unlink, lambda: result.write_text("")):
        assert flow.run(stage)[0] == 0
        spoil()
        starts, out = flow.run(stage)
        assert starts == 1
        assert reasons(out, stage) == [f"{stage} is unchanged, but {result} from its last run is missing or empty"]
        assert result.read_text() == "made\n"
    assert flow.run(stage)[0] == 0


@pytest.mark.parametrize("stage", ["syn", "drc"])
def test_logs_that_are_gone_and_results_edited_by_hand_run_nothing(flow, stage) -> None:
    flow.does = RESULTS + "echo log > program.log; mkdir -p top_logs; echo log > top_logs/1; echo 1 > .nfs01\n"
    flow.script = f"write_netlist {RESULT[stage]}\nputs {RESULT[stage]}\n"
    flow.run(stage)
    assert flow.run(stage, "--force")[0] == 1
    flow.result(stage).write_text("edited by hand\n")
    for name in ("program.log", ".nfs01", f"{stage}-output-full.json"):
        (flow.result(stage).parent / name).unlink()
    shutil.rmtree(flow.result(stage).parent / "top_logs")
    assert flow.run(stage)[0] == 0
    assert flow.result(stage).read_text() == "edited by hand\n"


@pytest.mark.parametrize("stage", ["syn", "drc"])
def test_a_run_in_another_run_folder_does_not_count(flow, stage) -> None:
    folders = [flow.root / "a", flow.root / "b"]
    for value, here in (("one", 0), ("two", 1), ("two", 0), ("one", 1)):
        flow.settings[{"syn": "synthesis.mocksynth.step1", "drc": "drc.my_waivers"}[stage]] = value
        flow.does = RESULTS.replace("made", value)
        starts, out = flow.run(stage, f"--{stage}_rundir", str(folders[here]))
        assert starts == 1, out
        assert (folders[here] / RESULT[stage]).read_text() == value + "\n"
        only_the_folder_is_new = (value, here) == ("two", 0)
        assert reasons(out, stage) == [f"{stage} is unchanged, but its last run was in {folders[1 - here]}"] * (
            only_the_folder_is_new)
        assert flow.run(stage, f"--{stage}_rundir", str(folders[here]))[0] == 0


def test_a_disk_that_was_full_hides_no_edit(flow, monkeypatch) -> None:
    def full(*_) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")
    flow.script = f"source {flow.root}/own.tcl\n"
    flow.write("own.tcl", "# one\n")
    flow.run("par")
    flow.write("own.tcl", "# two\n")
    with monkeypatch.context() as m:
        m.setattr("hammer.vlsi.last_run.LastRun._after_command", full)
        starts, out = flow.run("par")
        assert starts == 1 and "No space left on device" in out
    flow.write("own.tcl", "# three\n")
    assert [flow.run("par")[0] for _ in range(2)] == [1, 0]


def test_a_project_that_moved_is_still_skipped(flow, tmp_path, monkeypatch) -> None:
    flow.write("own.tcl", f"source {flow.root}/more.tcl\n")
    flow.write("more.tcl", "# one\n")
    flow.script = "source ../../own.tcl\n"
    flow.run("syn")
    flow.root.rename(tmp_path / "moved")
    flow.root, flow.obj = tmp_path / "moved", tmp_path / "moved" / "obj"
    monkeypatch.chdir(flow.root)
    assert flow.run("syn")[0] == 0
    flow.write("more.tcl", "# two\n")
    assert reasons(flow.run("syn")[1], "syn") == [f"{flow.root}/more.tcl has changed since the last syn run"]


@pytest.mark.parametrize("stage", ["syn", "drc"])
def test_a_project_whose_build_folder_lies_elsewhere_may_be_copied(flow, tmp_path, monkeypatch, stage) -> None:
    flow.write("own.tcl", "source [file dirname [info script]]/more.tcl\n")
    flow.write("more.tcl", "# one\n")
    flow.script = f"source {flow.root}/own.tcl\n"
    flow.obj = tmp_path / "scratch" / "build"
    flow.obj.parent.mkdir()
    assert [flow.run(stage)[0] for _ in range(2)] == [1, 0]
    first, copy = (flow.root, flow.obj), (tmp_path / "copy", tmp_path / "scratch" / "copy")
    for old, new in zip(first, copy):
        shutil.copytree(old, new)

    def edited(folders, text) -> int:
        flow.root, flow.obj = folders
        flow.script = f"source {flow.root}/own.tcl\n"
        monkeypatch.chdir(flow.root)
        flow.write("more.tcl", text)
        return flow.run(stage)[0]
    assert edited(copy, "# one\n") == 0
    assert edited(first, "# two\n") == 1
    assert edited(copy, "# one\n") == 0
    assert edited(copy, "# three\n") == 1
    assert edited(first, "# two\n") == 0


@pytest.mark.parametrize("stage", ["syn", "drc"])
def test_a_copy_of_a_project_reads_its_own_files_beside_the_folder_of_the_call(tmp_path, monkeypatch, capsys,
                                                                               stage) -> None:
    """The command is typed in chip/flow, and the script sources a file of chip/tools."""
    def use(chip: str) -> None:
        flow.root, flow.obj = tmp_path / chip / "flow", tmp_path / chip / "flow" / "obj"
        flow.script = f"source {tmp_path}/{chip}/tools/own.tcl\n"
        monkeypatch.chdir(flow.root)
    (tmp_path / "chip").mkdir()
    flow = ProgramFlow(tmp_path / "chip" / "flow", monkeypatch, capsys)
    use("chip")
    flow.write("../tools/own.tcl", "# one\n")
    assert [flow.run(stage)[0] for _ in range(2)] == [1, 0]
    shutil.copytree(tmp_path / "chip", tmp_path / "copy")
    use("copy")
    assert flow.run(stage)[0] == 0
    flow.write("../tools/own.tcl", "# two\n")
    assert [flow.run(stage)[0] for _ in range(2)] == [1, 0]
    use("chip")
    assert flow.run(stage)[0] == 0


def test_a_script_named_by_a_variable_that_a_hook_sets_counts(flow, monkeypatch) -> None:
    start_program = flow.start_program

    def with_a_variable(x: HammerTool) -> bool:
        monkeypatch.setenv("PLAN_DIR", str(flow.root / "plans"))
        return start_program(x)
    monkeypatch.setattr(flow, "steps", [HammerTool.make_step_from_function(with_a_variable)])
    flow.script = "source $env(PLAN_DIR)/own.tcl\n"

    def run() -> int:
        """A call from a terminal that does not have the variable."""
        monkeypatch.delenv("PLAN_DIR", raising=False)
        return flow.run("par")[0]
    flow.write("plans/own.tcl", "# one\n")
    assert [run() for _ in range(2)] == [1, 0]
    flow.write("plans/own.tcl", "# two\n")
    assert [run() for _ in range(2)] == [1, 0]


# What the program gets, the files that this needs, and the one of them that is edited. @ is the project folder.
CONTROL, TCL, PROGRAM = "control", "run.tcl", "run.sh"
NAMED = {
    "a file by its path from the run folder": (TCL, "read_def ../../plan.def\n", {}, "plan.def"),
    "a file that the script copies": (TCL, "file copy -force @/pads.io pads.io\n", {}, "pads.io"),
    "a file that a program in the run folder names": (PROGRAM, "#!/bin/sh\nexec @/program -f @/a.cfg\n", {}, "a.cfg"),
    "a script that a script sources":
        (TCL, "source ../../a.tcl\n", {"a.tcl": "puts hi; source -echo \"@/b/b.tcl\"\n"}, "b/b.tcl"),
    "a script beside the one that sources it":
        (TCL, "source {@/my scripts/a.tcl}\n",
         {"my scripts/a.tcl": "source [file join [file dirname [file normalize [info script]]] sub b.tcl]\n"},
         "my scripts/sub/b.tcl"),
    "a script in the folder above":
        (TCL, "source @/my\\ scripts/a.tcl\n",
         {"my scripts/a.tcl": "source [file dirname [file dirname [info script]]]/b.tcl\n"}, "b.tcl"),
    "a script in the folder that a variable holds":
        (TCL, "set ::dir \"@/my scripts\"\nset sub $dir/sub\n# source $sub/none.tcl\nsource ${sub}/b.tcl\n", {},
         "my scripts/sub/b.tcl"),
    "a script in the folder that an array holds":
        (TCL, "set ::dirs(my) @/scripts\nputs $none(x)/a.tcl\nsource $dirs(my)/b.tcl\n", {}, "scripts/b.tcl"),
    "a script that a loop takes from a list":
        (TCL, "foreach f {a.tcl b.tcl} {\n  source ../../scripts/$f\n}\n", {"scripts/a.tcl": "# one\n"},
         "scripts/b.tcl"),
    "a script that a loop finds": (TCL, "foreach f [glob @/scripts/*.tcl] {\n  source $f\n}\n", {}, "scripts/b.tcl"),
    "a script that a procedure names":
        (TCL, "proc load_it {name} { source @/scripts/my_$name.tcl }\nload_it b\n", {}, "scripts/my_b.tcl"),
    "a script that an unknown array names": (TCL, "source @/scripts/my_$names(b).tcl\n", {}, "scripts/my_b.tcl"),
    "a macro that a pattern finds": (TCL, "read_physical -lef [glob ../../lefs/*.lef]\n", {}, "lefs/a.lef"),
    "a script in the folder that a script goes to": (TCL, "cd @/scripts\nsource b.tcl\n", {}, "scripts/b.tcl"),
    "a library in a search folder":
        (TCL, "set_db init_lib_search_path {@/libs}\nread_libs {my.lib}\n", {}, "libs/my.lib"),
    "a script in the home folder": (TCL, "source ~/b.tcl\n", {}, "home/b.tcl"),
    "a script that a user keeps in the run folder":
        (TCL, "source b.tcl\nputs {done with b.tcl}\n", {}, "obj/syn-rundir/b.tcl"),
    "constraints on a line that goes on":
        (TCL, "create_constraint_mode -name m \\\n  -sdc_files [list \\\n@/a.sdc]\n",
         {"a.sdc": "read_sdc -echo \\\n  ../../clocks\n"}, "clocks"),
    "constraints without a suffix": (TCL, "read_sdc $::env(MY_RULES)/clocks\n", {}, "rules/clocks"),
    "the header of a header":
        (TCL, "read_hdl -sv {@/rtl/a.sv}\n",
         {"rtl/a.sv": "// a `include \"none.vh\"\n  `include \"b.vh\"\n",
          "rtl/b.vh": "`ifdef X `include \"c.vh\" `endif\n"}, "rtl/c.vh"),
    "memory contents": (TCL, "read_hdl @/rtl/a.sv\n", {"rtl/a.sv": "initial $readmemh(\"rom\", m);\n"}, "rtl/rom"),
    "memory contents that a parameter names":
        (TCL, "read_hdl @/rtl/a.sv\n", {"rtl/a.sv": "rom #(.INIT(\"../../rtl/rom.hex\")) r();\n"}, "rtl/rom.hex"),
    "a rule file that a deck includes":
        (CONTROL, "LAYOUT PRIMARY top\nINCLUDE \"@/deck\"\n", {"deck": "// INCLUDE no\nINCLUDE more.rul\n"},
         "more.rul"),
    "a rule file in a folder from the environment":
        (CONTROL, "include \"@/deck\"\n", {"deck": "#include <$MY_RULES/more.rs>\n"}, "rules/more.rs"),
    "a deck that a KLayout deck includes": ("@/deck", "", {"deck": "# %include more.lydrc\n"}, "more.lydrc"),
    "a netlist that a netlist includes":
        (CONTROL, "schematic_path \"@/a.cdl\" spice;\n", {"a.cdl": ".INCLUDE b.sp\n"}, "b.sp"),
}


@pytest.mark.parametrize("case", sorted(NAMED))
def test_an_edit_of_any_file_that_the_run_read_runs_the_stage_again(flow, monkeypatch, case) -> None:
    monkeypatch.setenv("MY_RULES", str(flow.root / "rules"))
    monkeypatch.setenv("HOME", str(flow.root / "home"))
    name, script, files, edited = NAMED[case]
    if name.startswith("@"):
        flow.command[1:] = ["-b", "-r", name.replace("@", str(flow.root))]
    else:
        flow.script_name = name
    if name == PROGRAM:
        flow.command = ["SCRIPT"]
    flow.script = script.replace("@", str(flow.root))
    for file, text in {**files, edited: "one\n"}.items():
        flow.write(file, text.replace("@", str(flow.root)))
    flow.run("syn")
    assert flow.run("syn")[0] == 0
    flow.write(edited, "two\n")
    starts, out = flow.run("syn")
    assert (starts, reasons(out, "syn")) == (1, [f"{flow.root / edited} has changed since the last syn run"])


def test_an_edit_of_a_rule_deck_runs_every_stage_that_reads_it(flow, tmp_path, monkeypatch) -> None:
    """The settings of syn and par hold no fingerprint of the technology's rule decks."""
    name = f"decks_{uuid.uuid4().hex[:8]}"
    package = tmp_path / "site" / name
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("from hammer.tech import HammerTechnology\ntech = HammerTechnology()\n")
    (package / "defaults.yml").write_text("{}\n")
    decks = {kind: flow.write(f"{kind}.rul", "// one\n") for kind in ("drc", "lvs")}
    (package / f"{name}.tech.json").write_text(json.dumps({"name": name, "installs": [], "libraries": [], **{
        f"{kind}_decks": [{"tool_name": "nop", "deck_name": "deck", "path": str(deck)}]
        for kind, deck in decks.items()}}))
    monkeypatch.syspath_prepend(str(tmp_path / "site"))
    flow.settings["vlsi.core.technology"] = name
    flow.script = "".join(f"my_rules {deck}\n" for deck in decks.values())
    for stage in sorted(RESULT):
        flow.run(stage)
        for deck in decks.values():
            assert flow.run(stage)[0] == 0
            deck.write_text(deck.read_text() + "// more\n")
            assert flow.run(stage)[0] == 1


def test_only_scripts_count_where_a_name_may_mean_many_files(flow) -> None:
    flow.write("scripts/a.tcl", "# one\n")
    flow.script = "foreach f {a.tcl} {source ../../scripts/$f}\n"
    for text in ("one", "two"):
        flow.write("scripts/notes.txt", f"{text}\n")
        assert flow.run("syn")[0] == int(text == "one")


def test_a_project_folder_may_have_a_space_in_its_name(tmp_path, monkeypatch, capsys) -> None:
    flow = ProgramFlow(tmp_path / "my design", monkeypatch, capsys)
    flow.write("own.tcl", "# one\n")
    flow.script = f"source {{{flow.root}/own.tcl}}\n"
    flow.run("par")
    assert flow.run("par")[0] == 0
    flow.write("own.tcl", "# two\n")
    assert flow.run("par")[0] == 1


@pytest.mark.parametrize("name, script", [
    ("own.tcl", "if {[file exists ../../own.tcl]} {source ../../own.tcl}\n"),
    ("own.io", "if {[file exists ../../own.io]} {read_io_file ../../own.io}\n"),
    ("obj/lvs-rundir/own.tcl", "if {[file exists own.tcl]} {\nsource own.tcl\n}\n"),
], ids=["sourced", "read", "in the run folder"])
def test_a_file_that_is_gone_or_new_runs_the_stage_again(flow, name, script) -> None:
    flow.script = script
    flow.run("lvs")
    for state, change in (("is new", lambda: flow.write(name, "# one\n")), ("is gone", (flow.root / name).unlink)):
        change()
        starts, out = flow.run("lvs")
        assert (starts, reasons(out, "lvs")) == (1, [f"{flow.root / name} {state} since the last lvs run"])
        assert flow.run("lvs")[0] == 0


def test_another_value_of_a_variable_in_a_path_runs_the_stage_again(flow, monkeypatch) -> None:
    flow.script = "source $env(MY_RULES)/a.tcl\n"
    for folder in ("one", "two"):
        flow.write(f"{folder}/a.tcl", f"# {folder}\n")
        monkeypatch.setenv("MY_RULES", str(flow.root / folder))
        assert flow.run("drc")[0] == 1
        assert flow.run("drc")[0] == 0


def test_a_switched_link_runs_the_stage_again(flow) -> None:
    for version in ("v1", "v2"):
        flow.write(f"{version}/a.tcl", f"# {version}\n")
    (flow.root / "scripts").symlink_to("v1")
    flow.script = "source ../../scripts/a.tcl\n"
    flow.run("syn")
    assert flow.run("syn")[0] == 0
    (flow.root / "scripts").unlink()
    (flow.root / "scripts").symlink_to("v2")
    assert flow.run("syn")[0] == 1


def test_a_run_folder_that_is_a_link_leads_to_the_files_that_the_program_sees(flow, tmp_path) -> None:
    (tmp_path / "scratch" / "deep" / "par").mkdir(parents=True)
    (flow.root / "par").symlink_to(tmp_path / "scratch" / "deep" / "par")
    seen = tmp_path / "scratch" / "a.tcl"
    seen.write_text("# one\n")
    flow.script = "source ../../a.tcl\n"
    flow.run("par", "--par_rundir", str(flow.root / "par"))
    assert flow.run("par", "--par_rundir", str(flow.root / "par"))[0] == 0
    seen.write_text("# two\n")
    assert reasons(flow.run("par", "--par_rundir", str(flow.root / "par"))[1], "par") == [
        f"{seen} has changed since the last par run"]


@pytest.mark.parametrize("slang", [True, False])
def test_headers_count_by_their_text_only_without_slang(flow, monkeypatch, slang) -> None:
    """With slang the RTL fingerprint sees what the RTL means, but neither way what $readmemh reads."""
    if slang:
        monkeypatch.setattr(rtl_check, "digest_units", lambda *args, **kwargs: ("0" * 64, []))
    rtl = "`include \"defs.vh\"\nmodule top(input a); initial $readmemh(\"rom.hex\", m); endmodule\n"
    flow.write("top.v", rtl)
    flow.write("defs.vh", "// one\n")
    flow.write("rom.hex", "00\n")
    flow.script = f"read_hdl {{{flow.root}/top.v}}\n"
    flow.run("syn")
    for name, text in (("defs.vh", "// two\n"), ("top.v", rtl + "// two\n")):
        flow.write(name, text)
        assert flow.run("syn")[0] == int(not slang)
    flow.write("rom.hex", "01\n")
    assert flow.run("syn")[0] == 1
    assert flow.run("syn")[0] == 0


def test_an_input_edited_during_the_run_runs_the_stage_once_more(flow) -> None:
    edited = flow.write("a.sdc", "# one\n")
    flow.script = f"create_constraint_mode -sdc_files {edited}\n"
    flow.does = RESULTS + "echo '# two' > ../../a.sdc\n"
    flow.run("par")
    flow.does = RESULTS
    starts, out = flow.run("par")
    assert (starts, reasons(out, "par")) == (1, [f"{edited} has changed since the last par run"])
    assert flow.run("par")[0] == 0


@pytest.mark.parametrize("script", ["read_def @/a.def\n", "source @/a.def\n", "set pins @/a.def\nread_def $pins\n"],
                         ids=["read", "sourced", "in a variable"])
def test_an_input_edited_during_every_run_counts_each_time(flow, script) -> None:
    flow.write("a.def", "# 0\n")
    flow.script = script.replace("@", str(flow.root))
    flow.does = RESULTS + "echo \"# $(wc -l < ../../starts.log)\" > ../../a.def\n"
    for _ in range(4):
        assert flow.run("par")[0] == 1
    flow.does = RESULTS
    assert (flow.run("par")[0], flow.run("par")[0]) == (1, 0)


@pytest.mark.parametrize("script", ["set rpt @/out.rpt\nreport_area > $rpt\n", "my_check @/out.rpt\n",
                                    "write_sdc @/out.rpt\nread_sdc @/out.rpt\n"],
                         ids=["in a variable", "by a command of the user", "read again"])
def test_a_report_that_every_run_writes_anew_runs_nothing(flow, script) -> None:
    flow.script = script.replace("@", str(flow.root))
    flow.does = RESULTS + "wc -l < ../../starts.log > ../../out.rpt\n"
    flow.run("par")
    for _ in range(2):
        assert flow.run("par", "--force")[0] == 1
        assert flow.run("par")[0] == 0


def test_what_a_run_made_outside_its_run_folder_may_be_gone(flow, monkeypatch, tmp_path) -> None:
    """A script that a hook writes, and reports that have the same text each time, also on a computer whose clock is
    ahead of that of its file server."""
    made, start_program, clock = tmp_path / "made.tcl", flow.start_program, time.time_ns

    def with_a_script_of_its_own(x: HammerTool) -> bool:
        made.write_text("# made\n")
        return start_program(x)
    monkeypatch.setattr(flow, "steps", [HammerTool.make_step_from_function(with_a_script_of_its_own)])
    monkeypatch.setattr(time, "time_ns", lambda: clock() + 3600 * 10 ** 9)
    flow.write("own.tcl", "# one\n")
    flow.script = (f"source {made}\nmy_check {flow.root}/one.rpt\nreport_area > {flow.root}/two.rpt\n"
                   f"source {flow.root}/own.tcl\n")
    flow.does = RESULTS + "echo same > ../../one.rpt; echo same > ../../two.rpt\n"
    flow.run("par")
    flow.run("par", "--force")
    for path in (made, flow.root / "one.rpt", flow.root / "two.rpt"):
        path.unlink()
    assert flow.run("par")[0] == 0
    flow.write("own.tcl", "# two\n")
    assert flow.run("par")[0] == 1


def test_two_stages_may_write_one_script_with_a_text_of_their_own(flow, monkeypatch) -> None:
    start_program, script = flow.start_program, flow.obj / "common.tcl"

    def with_the_common_script(x: HammerTool) -> bool:
        script.write_text(f"# for {os.path.basename(x.run_dir)}\n")
        return start_program(x)
    monkeypatch.setattr(flow, "steps", [HammerTool.make_step_from_function(with_the_common_script)])
    flow.script = f"source {script}\n"
    for starts in (1, 0, 0):
        assert [flow.run(stage)[0] for stage in ("syn", "par", "drc")] == [starts] * 3


def test_a_script_in_the_build_folder_counts_when_the_run_did_not_write_it(flow) -> None:
    flow.write("obj/own.tcl", "# one\n")
    flow.script = f"source {flow.obj}/own.tcl\n"
    assert [flow.run("par")[0] for _ in range(2)] == [1, 0]
    flow.write("obj/own.tcl", "# two\n")
    assert [flow.run("par")[0] for _ in range(2)] == [1, 0]


def test_a_report_from_before_the_first_run_runs_the_stage_once_more_at_most(flow) -> None:
    flow.write("out.rpt", "of an older version\n")
    flow.script = f"my_check {flow.root}/out.rpt\n"
    flow.does = RESULTS + "wc -l < ../../starts.log > ../../out.rpt\n"
    assert [flow.run("par")[0] for _ in range(4)] == [1, 1, 0, 0]


def test_what_the_run_writes_or_only_mentions_never_runs_it_again(flow, monkeypatch, tmp_path) -> None:
    """Reports outside the run folder have another text each time, and one script lives only as long as the step."""
    start_program = flow.start_program

    def with_scripts_of_its_own(x: HammerTool) -> bool:
        Path(x.run_dir, "part.tcl").write_text("# a part of run.tcl\n")
        (tmp_path / "temporary.tcl").write_text("# temporary\n")
        done = start_program(x)
        (tmp_path / "temporary.tcl").unlink()
        return done
    monkeypatch.setattr(flow, "steps", [HammerTool.make_step_from_function(with_scripts_of_its_own)])
    (flow.root / "reports").mkdir()
    reports, mentioned = f"{flow.root}/reports", ("a.tcl", "a.vh", "a.out", "obj/par-rundir/part.tcl")
    for name in mentioned:
        flow.write(name, "one\n")
    os.mkfifo(flow.root / "pipe.tcl")
    flow.write("a.sv", "/* `include \"a.vh\" */\n// `include \"a.vh\"\ninitial $dumpfile(\"a.out\");\n")
    flow.command += ["-rd", f"report={reports}/errors.lyrdb"]
    flow.script = (f"source part.tcl\nsource {tmp_path}/temporary.tcl\nsource {reports}/made_by_the_run.tcl\n"
                   f"# source {flow.root}/a.tcl\nsource {flow.root}/pipe.tcl\n"
                   f"read_hdl {flow.root}/a.sv\nreport_area > {reports}/area.txt\nwrite_sdc {reports}/out.sdc\n"
                   f"file copy -force x.txt {reports}/x.txt\ndefOut {reports}/top.def\nset f /proc/uptime\n"
                   f"if {{$report}} {{write_sdc {flow.root}/later.sdc}}\n")
    flow.does = RESULTS + "for f in errors.lyrdb area.txt out.sdc x.txt top.def; do\n" \
        f"wc -l < {flow.root}/starts.log > {reports}/$f\ndone\necho '# made' > {reports}/made_by_the_run.tcl\n"
    for _ in range(3):
        assert flow.run("par", "--force")[0] == 1
        for name in (*mentioned, "later.sdc"):
            flow.write(name, "two\n")
        assert flow.run("par")[0] == 0
        (flow.root / "later.sdc").unlink()


@pytest.fixture
def cached(flow, monkeypatch) -> dict:
    """The results in the shared cache, which syn uses here: {key: (stage, data, seconds, cpu seconds)}."""
    stored: dict = {}
    monkeypatch.setenv("HAMMER_PD_CACHE", "1")
    monkeypatch.setattr(pd_store, "store_stage_blob",
                        lambda stage, key, data, *args, **kwargs: stored.update({key: (stage, data, 1.0, 1.0)}))
    monkeypatch.setattr(pd_store, "load_stage_blob", stored.get)
    monkeypatch.setattr(pd_store, "stage_blob_runtime", lambda key: (1.0, 1.0) if key in stored else None)
    flow.write("a.tcl", "# one\n")
    flow.script = f"source {flow.root}/a.tcl\n"
    return stored


def test_a_restored_result_counts_as_the_last_run(flow, cached) -> None:
    there = ("syn", "--syn_rundir", str(flow.root / "there"))
    assert flow.run("syn")[0] == 1 and len(cached) == 1
    starts, out = flow.run(*there)
    assert (starts, len(reasons(out, "syn"))) == (0, 1)
    assert (flow.root / "there" / RESULT["syn"]).read_text() == "made\n"
    assert reasons(flow.run(*there)[1], "syn") == []
    assert len(reasons(flow.run("syn")[1], "syn")) == 1


@pytest.mark.parametrize("retried", [False, True])
def test_a_cached_result_of_an_older_file_is_not_restored(flow, cached, retried) -> None:
    flow.run("syn")
    flow.write("a.tcl", "# two\n")
    if retried:
        flow.does = "exit 1\n"
        assert flow.run("syn")[0] == 1
    flow.does = RESULTS.replace("made", "new")
    assert flow.run("syn")[0] == 1
    assert flow.result("syn").read_text() == "new\n"
    shutil.rmtree(flow.result("syn").parent)
    assert flow.run("syn")[0] == 0
    assert flow.result("syn").read_text() == "new\n"
    flow.settings["synthesis.mocksynth.step1"] = "another"
    assert flow.run("syn")[0] == 1
    del flow.settings["synthesis.mocksynth.step1"]
    assert flow.run("syn")[0] == 0
    assert flow.result("syn").read_text() == "new\n"


def test_a_cached_result_of_the_same_settings_and_files_is_restored(flow, cached) -> None:
    """The fingerprints see what the files in the settings of the stage hold, so each content has its own result."""
    flow.settings["synthesis.my_constraints"] = str(flow.write("a.sdc", "# one\n"))
    flow.script += f"read_sdc {flow.root}/a.sdc\n"
    for text, starts in (("one", 1), ("two", 1), ("one", 0)):
        flow.write("a.sdc", f"# {text}\n")
        flow.does = RESULTS.replace("made", text)
        assert flow.run("syn")[0] == starts
        assert flow.result("syn").read_text() == text + "\n"


def test_a_file_in_a_setting_of_a_tool_that_is_not_selected_counts_too(flow, cached) -> None:
    """A plugin of the project's own that is built on Hammer's Genus plugin reads such settings."""
    flow.settings["synthesis.genus.my_script"] = f"{flow.root}/a.tcl"
    flow.run("syn")
    for text in ("two", "three"):
        flow.write("a.tcl", f"# {text}\n")
        assert flow.run("syn")[0] == 1
        shutil.rmtree(flow.result("syn").parent)
        cached.clear()
        assert flow.run("syn")[0] == 1


def test_the_later_stages_stay_done_when_a_deleted_run_folder_is_restored(flow, cached) -> None:
    assert (flow.run("syn")[0], flow.run("par")[0]) == (1, 1)
    shutil.rmtree(flow.result("syn").parent)
    assert flow.run("syn")[0] == 0
    assert flow.result("syn").read_text() == "made\n"
    assert json.loads((flow.obj / "master_database.json").read_text())["par.needsToRerun"] is False


def test_the_note_of_a_deleted_run_folder_does_not_count(flow, cached) -> None:
    flow.run("syn")
    shutil.rmtree(flow.result("syn").parent)
    flow.write("a.tcl", "# two\n")
    flow.does = RESULTS.replace("made", "new")
    assert flow.run("syn", "--syn_rundir", str(flow.root / "there"))[0] == 1
    assert flow.run("syn")[0] == 0
    assert flow.result("syn").read_text() == "new\n"


def test_a_cached_result_that_another_run_folder_made_of_an_older_file_is_not_restored(flow, cached) -> None:
    flow.run("syn")
    flow.write("a.tcl", "# two\n")
    flow.does = RESULTS.replace("made", "new")
    assert flow.run("syn", "--syn_rundir", str(flow.root / "there"))[0] == 1
    flow.write("a.tcl", "# one\n")
    flow.does = RESULTS
    assert flow.run("syn")[0] == 1
    assert flow.result("syn").read_text() == "made\n"


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs a second process to kill")
@pytest.mark.parametrize("stage", ["syn", "drc"])
def test_a_run_that_was_killed_does_not_leave_the_result_before_it(flow, stage) -> None:
    flow.write("a.tcl", "# one\n")
    flow.script = "source ../../a.tcl\n"
    flow.run(stage)
    flow.write("a.tcl", "# two\n")
    flow.does = "kill -9 $PPID\n"
    child = os.fork()
    if not child:
        try:
            flow.run(stage)
        finally:
            os._exit(1)
    assert os.WIFSIGNALED(os.waitpid(child, 0)[1])
    flow.does = RESULTS
    assert flow.run(stage)[0] == 1
    assert flow.run(stage)[0] == 0


def test_hammer_mode_notes_nothing(flow) -> None:
    flow.settings["vlsi.core.build_system"] = "hammer"
    for stage in sorted(RESULT):
        for _ in range(2):
            assert flow.run(stage)[0] == 1
    assert not list(flow.obj.glob(".*"))


@pytest.mark.skipif(sys.platform == "win32" or not shutil.which("make"), reason="needs make")
def test_make_is_done_after_it_skipped_a_stage_whose_input_was_only_touched(tmp_path) -> None:
    p = Project(tmp_path / "design", "make")
    p.type("make buildfile && make syn")
    settle(tmp_path)
    os.utime(p.root / "top.v")
    age(p.root / "top.v", 300)
    p.type("make syn")
    assert p.runs() == ["run_synthesis sledge"]
    p.type("make -q syn")
    full = json.loads((p.obj / "syn-rundir" / "syn-output-full.json").read_text())
    assert full["synthesis.inputs.top_module"] == "top"
