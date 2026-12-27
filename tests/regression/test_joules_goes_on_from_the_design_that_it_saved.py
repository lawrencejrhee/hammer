import gzip
import json
import os
import re
import sys

import pytest

from hammer.power.joules import saved_design
from hammer.vlsi import CLIDriver, HammerTool, submit_command

# Does what the script says as far as files go, and keeps the commands of each run.
JOULES = '''#!{python}
import json, os, re, sys
script = sys.argv[sys.argv.index("-files") + 1]
with open(script) as f:
    commands = [line for line in f.read().splitlines() if line and not line.startswith(("#", "puts "))]
with open("{runs}", "a+") as f:
    f.write(json.dumps(commands) + "\\n")
    f.seek(0)
    now = 1000000000 + len(f.readlines())
for command in commands:
    if command.startswith(os.environ.get("JOULES_FAILS_AT", "no command")):
        print("Encountered problems processing file: " + script)
        sys.exit(0)
    if command.startswith("elaborate") and "JOULES_EDITS" in os.environ:
        with open("{edited}", "a") as f:
            f.write("// more\\n")
    saved = re.match(r"write_db .*-to_file (\\S+)$|close \\[open {{(.+)}} w\\]$", command)
    if saved:
        with open(saved[1] or saved[2], "w") as f:
            f.write(command)
        os.utime(saved[1] or saved[2], (now, now))
'''

RTL = "riscv-cpu,width=32"
LIBRARY = 'library (cells) {\n  time_unit : "1ns";\n  capacitive_load_unit (1.0, "pf");\n}\n'


class Flow:
    def __init__(self, tmp_path, monkeypatch) -> None:
        self.root, self.monkeypatch = tmp_path, monkeypatch
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(submit_command, "OUTPUT_WAIT_SECONDS", 0.0)
        (tmp_path / RTL / "inc").mkdir(parents=True)
        for name, text in {f"{RTL}/top.v": '`include "inc/size.vh"\nmodule top(input clk); endmodule\n',
                           f"{RTL}/inc/size.vh": '`include "width.vh"\n',
                           f"{RTL}/inc/width.vh": "`define WIDTH 1\n",
                           "cells.lib": LIBRARY, "more.sdc": "set_max_fanout 8 [current_design]\n",
                           "a.saif": "a", "b.saif": "b"}.items():
            (tmp_path / name).write_text(text)
        with gzip.open(tmp_path / "ram.lib.gz", "wb") as f:
            f.write(LIBRARY.encode())
        self.install("joules")
        self.settings = {
            "vlsi.core.technology": "hammer.technology.nop",
            "vlsi.core.power_tool": "hammer.power.joules",
            "vlsi.core.build_system": "make",
            "vlsi.inputs.supplies": {"power": [{"name": "VDD"}], "ground": [{"name": "VSS"}],
                                     "VDD": "1.8 V", "GND": "0 V"},
            "vlsi.inputs.power_spec_mode": "auto",
            "vlsi.inputs.power_spec_type": "cpf",
            "vlsi.inputs.hierarchical.config_source": "none",
            "vlsi.inputs.mmmc_corners": [{"name": "tt", "type": "extra", "voltage": "1.8 V", "temp": "25 C"}],
            "vlsi.technology.extra_libraries": [{"library": {
                "nldm_liberty_file": str(tmp_path / name), "corner": {"nmos": "typical", "pmos": "typical",
                                                                      "temperature": "25 C"},
                "supplies": {"VDD": "1.8 V", "GND": "0 V"}, "provides": [{"lib_type": "stdcell"}]}}
                for name in ("cells.lib", "ram.lib.gz")],
            "power.joules.joules_bin": str(tmp_path / "joules"),
            "power.inputs.level": "rtl",
            "power.inputs.top_module": "top",
            "power.inputs.tb_name": "tb",
            "power.inputs.tb_dut": "dut",
            "power.inputs.input_files": [f"{RTL}/top.v"],
            "power.inputs.saifs": ["a.saif"],
        }
        self.hooks = []

    def install(self, name, release="") -> None:
        joules = self.root / name
        joules.parent.mkdir(exist_ok=True)
        joules.write_text(JOULES.format(python=sys.executable, runs=self.root / "runs",
                                        edited=self.root / RTL / "top.v") + f"# {release}\n")
        joules.chmod(0o755)

    def power(self, *flags, ends_with=0, **settings) -> list:
        """Run power and return the commands that Joules got."""
        self.settings.update({key.replace("__", "."): value for key, value in settings.items()})
        (self.root / "project.json").write_text(json.dumps(self.settings))
        hooks = self.hooks

        class Driver(CLIDriver):
            def get_extra_power_hooks(self):
                return list(hooks)

        before = self.runs()
        with pytest.raises(SystemExit) as end:
            Driver().main(args=["power", *flags, "-p", "project.json", "--obj_dir", str(self.root / "obj")])
        assert (end.value.code or 0) == ends_with
        assert len(self.runs()) == len(before) + 1
        return self.runs()[-1]

    def runs(self) -> list:
        runs = self.root / "runs"
        return [json.loads(line) for line in runs.read_text().splitlines()] if runs.exists() else []


@pytest.fixture
def flow(tmp_path, monkeypatch) -> Flow:
    return Flow(tmp_path, monkeypatch)


def _builds(commands) -> bool:
    built = [command.split()[0] for command in commands if command.startswith(("read_hdl", "elaborate", "syn_power"))]
    assert built in ([], ["read_hdl", "elaborate", "syn_power"])
    return bool(built)


def _append(command):
    def hook(x: HammerTool) -> bool:
        x.append(command)
        return True
    hook.__name__ = re.sub(r"\W", "_", command)
    return hook


def test_another_program_is_measured_on_the_saved_design(flow) -> None:
    first = flow.power()
    second = flow.power(power__inputs__saifs=["b.saif"])
    assert _builds(first) and not _builds(second)
    start = first.index("read_db pre_report_power")
    libraries = next(i for i, command in enumerate(first) if command.startswith("read_libs "))
    report = [command.replace("a.saif", "b.saif").replace("a_saif", "b_saif") for command in first[start:]]
    assert second == [*first[:libraries], "read_db pre_report_power", *report]
    assert any(c.startswith(f"read_stimulus -file {flow.root}/b.saif ") for c in second)


@pytest.mark.parametrize("name", [f"{RTL}/top.v", f"{RTL}/inc/size.vh", f"{RTL}/inc/width.vh", "cells.lib",
                                  "ram.lib.gz", "more.sdc"])
def test_an_edit_of_any_file_of_the_design_builds_it_again(flow, name) -> None:
    flow.hooks = [HammerTool.make_pre_insertion_hook("synthesize_design", _append(f"read_sdc {flow.root}/more.sdc"))]
    assert _builds(flow.power(power__inputs__defines=["CPU", "OUT=1"])) and not _builds(flow.power())
    file = flow.root / name
    file.write_bytes(gzip.compress(b"/* new */" + LIBRARY.encode()) if name.endswith(".gz")
                     else file.read_bytes() + b"\n")
    assert _builds(flow.power()) and not _builds(flow.power())


def test_a_header_that_was_missing_builds_it_again(flow) -> None:
    header = flow.root / RTL / "inc" / "width.vh"
    header.unlink()
    assert _builds(flow.power()) and not _builds(flow.power())
    header.write_text("`define WIDTH 2\n")
    assert _builds(flow.power()) and not _builds(flow.power())


def test_a_setting_of_the_design_builds_it_again(flow) -> None:
    assert _builds(flow.power())
    assert _builds(flow.power(power__inputs__defines=["FAST"])) and not _builds(flow.power())
    supplies = {**flow.settings["vlsi.inputs.supplies"], "VDD": "1.6 V"}  # Only the power file names it.
    assert _builds(flow.power(vlsi__inputs__supplies=supplies)) and not _builds(flow.power())


def test_another_release_builds_it_again(flow) -> None:
    for release in ("21", "23"):
        flow.install(f"release{release}/joules-by-name", release)
    path = os.environ["PATH"]
    flow.monkeypatch.setenv("PATH", f"{flow.root}/release21:{path}")
    assert _builds(flow.power(power__joules__joules_bin="joules-by-name")) and not _builds(flow.power())
    flow.monkeypatch.setenv("PATH", f"{flow.root}/release23:{path}")
    assert _builds(flow.power()) and not _builds(flow.power())
    flow.install("release23/joules-by-name", "25")
    assert _builds(flow.power()) and not _builds(flow.power())


@pytest.mark.parametrize("command", ["source extra.tcl", "set margin 3", "read_libs [glob *.lib]", "read_sdc $more",
                                     "set_db init_hdl_search_path rtl", "report_area > area.rpt"])
def test_a_command_that_may_bring_in_more_builds_it_in_each_run(flow, command, capfd) -> None:
    flow.hooks = [HammerTool.make_post_insertion_hook("init_design", _append(command))]
    assert _builds(flow.power()) and _builds(flow.power())
    assert f"Joules builds the design in each run, as only Joules knows all that this brings in: {command}" in \
        capfd.readouterr().out


@pytest.mark.parametrize("command, text, known", [
    ("read_sdc", "create_clock clk -name clk -period 20.0\nset_input_delay 4.0 -clock clk [get_ports read_en]\n", True),
    ("read_sdc", "# source of the clock\ncreate_generated_clock -name slow -source clk [get_pins u_env/q]\n", True),
    ("read_sdc", "  source more.sdc\n", False),
    ("read_sdc", "if {$fast} {source more.sdc}\n", False),
    ("read_sdc", "set_load $env(LOAD) [all_outputs]\n", False),
    ("read_sdc", "set f [open pins.txt]\n", False),
    ("read_power_intent -cpf", "create_nominal_condition -name nominal -voltage 1.8\n", True),
    ("read_power_intent -cpf", "include more.cpf\n", False),
    ("read_power_intent -cpf", "define_library_set -name fast -libraries { more.lib }\n", False),
    ("read_power_intent -1801", "load_upf more.upf\n", False),
    ("read_hdl -sv", "module top; initial $readmemh(FILE, mem); endmodule\n", True),
    ("read_hdl -sv", "`include `HEADER\n", False),
    ("read_netlist", "module top; endmodule\0", False),
    ("read_hdl -f", "top.v\n", False),
    ("read_hdl", None, False),
])
def test_what_is_known_of_the_files_of_a_design(tmp_path, command, text, known) -> None:
    if text is not None:
        (tmp_path / "file").write_text(text)
    if known:
        assert set(saved_design.inputs(f"{command} file", str(tmp_path))) == {"the commands", f"{tmp_path}/file"}
    else:
        with pytest.raises(saved_design.NotKnown):
            saved_design.inputs(f"{command} file", str(tmp_path))


def test_a_header_counts_in_each_place_where_joules_looks_for_it(tmp_path, monkeypatch) -> None:
    run, rtl, home = tmp_path / "run", tmp_path / "rtl", tmp_path / "home"
    for folder in (run, rtl, home):
        folder.mkdir()
    monkeypatch.setenv("HOME", str(home))
    (rtl / "top.v").write_text('`include <size.vh>\n`include "~/clock.vh"\nparameter FILE = "rom.hex";\n')
    for file in (home / "clock.vh", rtl / "rom.hex"):
        file.write_text("00")
    assert saved_design.inputs(f"read_hdl {rtl}/top.v", str(run)).items() >= {
        f"{rtl}/size.vh": "", f"{run}/size.vh": "", f"{home}/clock.vh": saved_design.digest(f"{home}/clock.vh"),
        f"{rtl}/rom.hex": saved_design.digest(f"{rtl}/rom.hex")}.items()


def test_the_design_is_built_again_when_asked_for(flow) -> None:
    flow.power()
    assert _builds(flow.power("--force")) and not _builds(flow.power())
    assert _builds(flow.power("--from_step", "init_design")) and not _builds(flow.power())
    assert not _builds(flow.power("--only_step", "report_power")) and not _builds(flow.power())
    flow.monkeypatch.setenv("HAMMER_SUBSTEP_RESUME", "0")
    assert _builds(flow.power())
    flow.monkeypatch.delenv("HAMMER_SUBSTEP_RESUME")
    assert _builds(flow.power(vlsi__core__build_system="hammer"))


def test_a_failed_report_keeps_the_design_but_a_second_failure_builds_it_again(flow) -> None:
    flow.monkeypatch.setenv("JOULES_FAILS_AT", "compute_power")
    assert _builds(flow.power(ends_with=1))
    assert not _builds(flow.power(ends_with=1))
    assert _builds(flow.power(ends_with=1))
    flow.monkeypatch.delenv("JOULES_FAILS_AT")
    assert not _builds(flow.power())


def test_a_run_that_stopped_before_it_saved_the_design_leaves_nothing_to_go_on_from(flow) -> None:
    flow.power()
    flow.power(power__inputs__defines=["FAST"])
    flow.monkeypatch.setenv("JOULES_FAILS_AT", "syn_power")
    assert _builds(flow.power(power__inputs__defines=["SLOW"], ends_with=1))
    flow.monkeypatch.delenv("JOULES_FAILS_AT")
    assert _builds(flow.power()) and not _builds(flow.power())


def test_only_the_design_that_the_run_itself_saved_counts(flow) -> None:
    flow.power()
    for name in ("pre_synthesize_design", "pre_report_power"):
        saved = flow.root / "obj" / "power-rundir" / name
        saved.write_text("another design")
        assert _builds(flow.power()) and not _builds(flow.power())
        saved.unlink()
        assert _builds(flow.power()) and not _builds(flow.power())


def test_an_edit_during_the_run_does_not_count_as_built(flow) -> None:
    flow.monkeypatch.setenv("JOULES_EDITS", "1")
    assert _builds(flow.power())
    flow.monkeypatch.delenv("JOULES_EDITS")
    assert _builds(flow.power()) and not _builds(flow.power())


def test_hooks_run_as_they_do_from_the_step_report_power(flow) -> None:
    flow.hooks = [HammerTool.make_persistent_hook(_append("set_db always 1")),
                  HammerTool.make_pre_persistent_hook("synthesize_design", _append("set_db until_synthesize 1")),
                  HammerTool.make_pre_persistent_hook("report_power", _append("set_db until_report 1")),
                  HammerTool.make_post_persistent_hook("init_design", _append("set_db after_init 1")),
                  HammerTool.make_post_persistent_hook("report_power", _append("set_db after_report 1")),
                  HammerTool.make_post_insertion_hook("report_power", _append("own_report"))]
    first, second, from_step = flow.power(), flow.power(), flow.power("--from_step", "report_power")
    assert _builds(first) and second[:-2] == from_step[:-2]
    own = ("set_db always 1", "set_db until_synthesize 1", "set_db until_report 1", "set_db after_init 1",
           "set_db after_report 1", "own_report")
    assert [c for c in second if c in own] == [own[0], *own[2:]]


def test_a_hook_that_edits_the_whole_script_does_not_move_the_cut(flow) -> None:
    def in_front(x: HammerTool) -> bool:
        x.output[:0] = ["set_db first 1", "set_db second 2"]
        return True
    flow.hooks = [HammerTool.make_post_insertion_hook("report_power", in_front)]
    first, second = flow.power(), flow.power()
    start = first.index("read_db pre_report_power")
    assert _builds(first) and not _builds(second)
    assert second[second.index("read_db pre_report_power") + 1:] == first[start:]
