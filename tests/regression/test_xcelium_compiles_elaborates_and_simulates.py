import json

import pytest

from hammer.vlsi import HammerDriver, HammerDriverOptions

# Notes its arguments with the files that they name, and fails in the step that the file "broken" names
XRUN = """#!/bin/sh
cd {here}
for a; do case $a in *.arg|*.tcl) cat "$a"; echo;; *) echo "arg $a";; esac; done >> calls.txt
if grep -qxe "$1" broken 2>/dev/null; then echo "xrun: *E,FAILED"; exit 1; fi
"""


def _simulate(tmp_path, broken="", **settings):
    """Whether the stage succeeds, what xrun was given, and the simulation's outputs."""
    xrun = tmp_path / "xrun"
    xrun.write_text(XRUN.format(here=tmp_path))
    xrun.chmod(0o755)
    (tmp_path / "broken").write_text(broken + "\n")
    for name in ("top.v", "bench.v"):
        (tmp_path / name).write_text(f"module {name[:-2]}; endmodule\n")
    (tmp_path / "project.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.sim_tool": "hammer.sim.xcelium",
        "vlsi.inputs.power_spec_mode": "empty",
        "cadence.cadence_home": "/nowhere",
        "cadence.CDS_LIC_FILE": "",
        "sim.xcelium.xcelium_bin": str(xrun),
        "sim.inputs.top_module": "top",
        "sim.inputs.input_files": [str(tmp_path / "top.v"), str(tmp_path / "bench.v")],
        "sim.inputs.level": "rtl",
        "sim.inputs.tb_name": "bench",
        "sim.inputs.tb_dut": "dut",
        "sim.inputs.timescale": "1ns/1ps",
        **settings,
    }))
    driver = HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(tmp_path / "project.json")],
        log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "obj")))
    assert driver.load_sim_tool()
    passed, _ = driver.run_sim()
    return passed, (tmp_path / "calls.txt").read_text(), driver.sim_tool


def test_a_plain_simulation_runs_the_three_steps_and_dumps_nothing(tmp_path) -> None:
    passed, calls, tool = _simulate(tmp_path)
    assert passed
    assert [line for line in calls.splitlines() if line in ("arg -compile", "arg -elaborate", "arg -R")] == [
        "arg -compile", "arg -elaborate", "arg -R"]
    assert "dumpsaif" not in calls and "database" not in calls
    assert tool.output_saifs == [] and tool.output_waveforms == []


@pytest.mark.parametrize("timescale", [None, "1ns/1ps"])
def test_a_project_needs_no_timescale(tmp_path, timescale) -> None:
    calls = _simulate(tmp_path, **{"sim.inputs.timescale": timescale})[1]
    assert calls.count("-timescale ") == calls.count("-timescale 1ns/1ps\n") == (0 if timescale is None else 3)


def test_the_options_of_the_project_reach_their_step(tmp_path) -> None:
    calls = _simulate(tmp_path, **{"sim.xcelium.compile_opts": ["-for_compile"],
                                   "sim.xcelium.elab_opts": ["-for_elaborate"]})[1]
    compiled, rest = calls.split("arg -elaborate")
    elaborated, simulated = rest.split("arg -R")
    assert "-for_compile" in compiled and "-for_compile" not in elaborated + simulated
    assert "-for_elaborate" in elaborated and "-for_elaborate" not in compiled + simulated


@pytest.mark.parametrize("step, ran", [("-compile", 1), ("-elaborate", 2), ("-R", 3)])
def test_the_stage_fails_at_the_step_that_xrun_fails(tmp_path, capfd, step, ran) -> None:
    passed, calls, _ = _simulate(tmp_path, broken=step)
    assert not passed
    assert sum(calls.count(f"arg {name}\n") for name in ("-compile", "-elaborate", "-R")) == ran
    assert "xrun failed in" in capfd.readouterr().out


DUMP = "dumpsaif -output ucli.saif -overwrite -hierarchy -scope bench.dut"


@pytest.mark.parametrize("start, begin", [
    ("100ns", f"stop -create -time 100.0ns -absolute -continue -execute {{{DUMP}}}"), ("0ns", DUMP)])
def test_activity_is_dumped_between_the_given_times(tmp_path, start, begin) -> None:
    _, calls, tool = _simulate(tmp_path, **{
        "sim.inputs.saif": {"mode": "time", "start_time": start, "end_time": "600ns"}})
    script = [line.strip() for line in calls.splitlines()]
    end = "stop -create -time 600.0ns -absolute -continue -execute {dumpsaif -end; set ::saif_ended 1}"
    assert script.index(begin) < script.index(end) < script.index("run")
    assert script.index("run") < script.index("if {![info exists ::saif_ended]} {dumpsaif -end}")
    assert tool.output_saifs == [f"{tool.run_dir}/ucli.saif"]


@pytest.mark.parametrize("mode, passes, message", [
    ("trigger", False, "Trigger SAIF mode currently unsupported"),
    ("always", True, "Bad sim.inputs.saif.mode: always")])
def test_a_mode_that_dumps_no_activity_promises_no_file(tmp_path, capfd, mode, passes, message) -> None:
    (tmp_path / "calls.txt").write_text("")
    passed, calls, tool = _simulate(tmp_path, **{"sim.inputs.saif": {"mode": mode}})
    assert passed is passes and message in capfd.readouterr().out
    assert "dumpsaif" not in calls and ("arg -compile" in calls) is passes
    assert not passes or tool.output_saifs == []


@pytest.mark.parametrize("dump, readable", [
    ({}, False), ({"sim.inputs.saif": {"mode": "full"}}, True), ({"sim.inputs.waveform": {"type": "VCD"}}, True)])
def test_the_simulator_may_read_every_signal_that_it_dumps(tmp_path, dump, readable) -> None:
    assert ("-access +r" in _simulate(tmp_path, **dump)[1].splitlines()) is readable


@pytest.mark.parametrize("kind, extension", [("VCD", "vcd"), ("EVCD", "evcd"), ("SHM", "shm")])
def test_a_waveform_is_dumped_when_the_project_asks_for_one(tmp_path, kind, extension) -> None:
    _, calls, tool = _simulate(tmp_path, **{"sim.inputs.waveform": {"type": kind, "probe_paths": ["bench.dut"]}})
    opened, = [line for line in calls.splitlines() if line.startswith("database -open ")]
    assert f"-{extension} " in opened and " -default" in opened and "database -close" in calls
    assert ("-incsize 5G" in calls) is (kind == "SHM")
    assert tool.output_waveforms == [f"{tool.run_dir}/waveform.{extension}"]


def _tcl(calls):
    """The commands of the simulation's Tcl script."""
    lines = [line.strip() for line in calls.splitlines()]
    return lines[next(i for i, line in enumerate(lines) if line.startswith("source ")):]


@pytest.mark.parametrize("saif, dump", [
    ({"mode": "full"}, "dumpsaif -output ucli.saif -overwrite -hierarchy -scope bench.dut"),
    ({"mode": "trigger_raw", "start_trigger_raw": "-on go", "end_trigger_raw": "-off stop"},
     "dumpsaif -output ucli.saif -overwrite -hierarchy -scope bench.dut -on go -off stop"),
])
@pytest.mark.parametrize("compression", [False, True])
def test_the_script_opens_the_dumps_before_the_run_and_closes_them_after_it(tmp_path, saif, dump, compression) -> None:
    calls = _simulate(tmp_path, **{
        "sim.inputs.saif": saif,
        "sim.inputs.waveform": {"type": "SHM", "dump_name": "waves", "shm_incr": "2G", "compression": compression}})[1]
    script = [line.split() for line in _tcl(calls)]
    assert script[0][1].endswith("/xmsimrc")
    compress = ["-compress"] if compression else []
    assert script[1:] == [
        ["database", "-open", "-shm", "shmdb", "-into", "waves.shm", "-event", "-default", *compress, "-incsize", "2G"],
        ["probe", "-create", "bench.dut", "-all", "-depth", "all"],
        dump.split(),
        ["run"],
        ["if", "{![info", "exists", "::saif_ended]}", "{dumpsaif", "-end}"],
        ["database", "-close", "*db"],
        ["exit"]]


@pytest.mark.parametrize("own, probes", [
    ({}, ["probe -create bench.dut -all -depth all"]),
    ({"probe_paths": ["bench.dut -all", "bench.clk"]}, ["probe -create bench.dut -all", "probe -create bench.clk"]),
    ({"tcl_opts": ["probe -create bench -ports"]}, ["probe -create bench -ports"]),
])
def test_a_waveform_holds_the_whole_design_unless_the_project_says_what(tmp_path, own, probes) -> None:
    calls = _simulate(tmp_path, **{"sim.inputs.waveform": {"type": "VCD", **own}})[1]
    script = [line.strip() for line in calls.splitlines()]
    assert [line for line in script if line.startswith("probe ")] == probes
    assert script.index(probes[-1]) < script.index("run")


@pytest.mark.parametrize("level", ["rtl", "syn"])
def test_the_models_of_the_technology_are_elaborated_at_every_level(tmp_path, level) -> None:
    (tmp_path / "ram.v").write_text("module ram; endmodule\n")
    (tmp_path / "regs.json").write_text("[]")
    calls = _simulate(tmp_path, **{
        "sim.inputs.level": level, "sim.inputs.all_regs": str(tmp_path / "regs.json"),
        "vlsi.technology.extra_libraries": [{"library": {"verilog_sim": str(tmp_path / "ram.v")}}]})[1]
    elaborated = calls.split("arg -elaborate")[1].split("arg -R")[0]
    assert elaborated.splitlines().count(str(tmp_path / "ram.v")) == 1


def test_registers_in_generate_blocks_get_their_first_value(tmp_path) -> None:
    names = ["\\gen[0].q_reg[1]\\", "\\gen_blk.u1\\/state_reg", "\\counter_reg[1]", "core/run_reg"]
    (tmp_path / "regs.json").write_text(json.dumps([{"path": name, "pin": "Q"} for name in names]))
    calls = _simulate(tmp_path, **{"sim.inputs.level": "syn", "sim.inputs.all_regs": str(tmp_path / "regs.json"),
                                   "sim.inputs.gl_register_force_value": 1})[1]
    assert {line for line in calls.splitlines() if line.startswith("deposit ")} == {
        f"deposit bench.dut.{name}.Q = 1" for name in (
            "@{\\gen[0].q_reg[1] }", "@{\\gen_blk.u1 }.state_reg", "@{\\counter_reg[1] }", "core.run_reg")}


def test_the_steps_get_the_defines_the_folders_and_the_options_of_the_simulation(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    calls = _simulate(tmp_path, **{"sim.inputs.defines": ["WIDTH=8", "FAST"],
                                   "sim.inputs.incdir": ["/rtl/include", "src/include"],
                                   "sim.inputs.options": ["+seed=1"]})[1]
    compiled, rest = calls.split("arg -elaborate")
    elaborated, simulated = rest.split("arg -R")
    options = {"-define WIDTH=8", "-define FAST", "-incdir /rtl/include", f"-incdir {tmp_path}/src/include",
               f"{tmp_path}/bench.v"}
    for step in (compiled, elaborated):
        assert options <= set(step.splitlines())
    assert [step.splitlines().count("+seed=1") for step in (compiled, elaborated, simulated)] == [0, 0, 1]


@pytest.mark.parametrize("annotated", [False, True])
def test_a_netlist_runs_with_its_delays_or_with_none(tmp_path, annotated) -> None:
    (tmp_path / "regs.json").write_text("[]")
    _, calls, tool = _simulate(tmp_path, **{
        "sim.inputs.level": "par", "sim.inputs.all_regs": str(tmp_path / "regs.json"),
        "sim.inputs.timing_annotated": annotated, "sim.inputs.sdf_file": "/par/top.sdf"})
    elaborated = calls.split("arg -elaborate")[1].split("arg -R")[0].splitlines()
    delays = {f"-sdf_cmd_file {tool.sdf_cmd_file}", "-sdf_verbose", "-negdelay"}
    none = {"-notimingchecks", "-delay_mode zero"}
    assert (delays if annotated else none) <= set(elaborated) and not (none if annotated else delays) & set(elaborated)


@pytest.mark.parametrize("folder", ["", "delays/"])
def test_the_delays_are_found_from_the_folder_of_the_project(tmp_path, monkeypatch, folder) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "regs.json").write_text("[]")
    sdf = f"{folder}top.sdf" if folder else f"{tmp_path}/top.sdf"
    tool = _simulate(tmp_path, **{"sim.inputs.level": "syn", "sim.inputs.all_regs": "regs.json",
                                  "sim.inputs.timing_annotated": True, "sim.inputs.sdf_file": sdf})[2]
    with open(tool.sdf_cmd_file) as f:
        assert f.readline().strip() == f'SDF_FILE = "{tmp_path}/{folder}top.sdf",'
