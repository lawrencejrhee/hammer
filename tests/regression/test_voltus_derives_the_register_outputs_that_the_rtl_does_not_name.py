import json
import os

import pytest

from hammer.vlsi import HammerDriver, HammerDriverOptions, submit_command

NAMED, GUESSED = "activity_file", "sequential_activity"
REGISTERS = {
    "one output": {"Q": ("IQ", NAMED, 0.5, 6.0)},
    "three outputs": {"Q": ("IQ", NAMED, 0.5, 6.0), "QN": ("IQN", GUESSED, 0.5, 9.0), "SO": ("IQ", GUESSED, 0.5, 9.0)},
    "cpu/pc[3][0]": {"Q": ("IQ", NAMED, 0.9, 8.0), "QN": ("IQN", GUESSED, 0.5, 100.0)},
    "low side": {"Q": ("IQ1", "propagation", 0.4, 100.0), "Q_N": ("IQ_N1", NAMED, 0.25, 4.0)},
    "latch": {"Q": ("IQ", NAMED, 0.0, 0.0), "QB": ("!IQ", GUESSED, 0.5, 100.0)},
    "quoted": {"QB": ("(IQ)'", GUESSED, 0.5, 100.0), "Q": ("(IQ)", NAMED, 1.0, 0.0)},
    "two bits": {"Q1": ("IQ1", NAMED, 0.5, 6.0), "QN2": ("IQN2", GUESSED, 0.5, 100.0)},
    "bank of two bits": {"Q0": ("IQ", NAMED, 0.5, 6.0), "Q1": ("IQ", GUESSED, 0.5, 100.0)},
    "state table": {"Q": ("", NAMED, 0.5, 6.0), "QN": ("", GUESSED, 0.5, 100.0)},
    "gated output": {"Q": ("IQ", NAMED, 0.5, 6.0), "QN": ("!(IQ SE)", GUESSED, 0.5, 100.0)},
    "both inverted": {"QN": ("IQN", NAMED, 0.5, 6.0), "SON": ("!IQ", GUESSED, 0.5, 100.0)},
    "both named": {"Q": ("IQ", NAMED, 0.5, 6.0), "QN": ("IQN", NAMED, 0.5, 6.0)},
    "none named": {"Q": ("IQ", GUESSED, 0.5, 100.0), "QN": ("IQN", GUESSED, 0.5, 100.0)},
    "divided clock": {"Q": ("IQ", NAMED, 0.5, 6.0), "QN": ("IQN", "sdc/twf", 0.5, 50.0)},
    "no net": {"Q": ("IQ", NAMED, 0.5, 6.0), "QN": ("IQN", "", "", "")},
    "no net at all": {"Q": ("IQ", "", "", "")},
    "one unnamed output": {"Q": ("IQ", GUESSED, 0.5, 100.0)},
    "buffered": {"Q": ("IQ", GUESSED, 0.5, 100.0)},
    "buffered twice": {"Q": ("IQ", "propagation", 0.5, 100.0), "QN": ("IQN", GUESSED, 0.5, 100.0)},
    "inverted": {"QN": ("IQN", GUESSED, 0.5, 100.0), "SO": ("IQ", GUESSED, 0.5, 9.0), "Q": ("IQ", GUESSED, 0.5, 9.0)},
    "only logic behind": {"Q": ("IQ", GUESSED, 0.5, 100.0)},
    "buffered clock": {"Q": ("IQ", "sdc/twf", 0.5, 50.0)},
    "one inverter": {"QN": ("IQN", GUESSED, 0.5, 100.0)},
    "three inverters": {"Q": ("IQ", GUESSED, 0.5, 100.0), "QN": ("IQN", GUESSED, 0.5, 100.0)},
    "named logic behind": {"Q": ("IQ", GUESSED, 0.5, 100.0)},
    "ring of buffers": {"Q": ("IQ", GUESSED, 0.5, 100.0)},
    "many buffers": {"Q": ("IQ", GUESSED, 0.5, 100.0)},
    "only a port": {"Q": ("IQ", GUESSED, 0.5, 100.0)},
    "core/tag_reg[5]": {"Q": ("IQ", GUESSED, 0.5, 100.0), "QN": ("IQN", NAMED, 0.2, 3.0)},
    "core/tag_reg[6]": {"Q": ("IQ", NAMED, 0.2, 3.0), "QN": ("IQN", GUESSED, 0.5, 100.0)},
    "a_reg/b_reg": {"QN": ("IQN", NAMED, 0.0, 0.0)},
    "chip_select_reg": {"QN": ("IQN", NAMED, 0.1, 2.0)},
    "flag_reg": {"Q": ("IQ", GUESSED, 0.5, 100.0)},
    "mark_reg": {"QN": ("IQN", GUESSED, 0.5, 100.0)},
}
NETS = {"core/tag_reg[5]/QN": "core/tag[5]", "core/tag_reg[6]/Q": "core/tag[6]", "a_reg/b_reg/QN": "a_reg/b",
        "chip_select_reg/QN": "chip_select_n", "inv12/X": "flag", "inv13/X": "mark"}
BEHIND = {
    "buffered/Q": ["inv1", "buf1"], "buf1/X": ["port:out", "gate", "buf2"], "buf2/X": [], "inv1/X": [],
    "buffered twice/Q": ["buf3"], "buf3/X": ["gate", "buf4"], "buf4/X": ["gate"],
    "inverted/QN": ["inv2"], "inv2/X": ["inv3", "inv4"], "inv3/X": ["buf5"], "inv4/X": [], "buf5/X": [],
    "only logic behind/Q": ["gate", "buf6"], "buf6/X": ["gate"], "buffered clock/Q": ["buf7"], "buf7/X": ["gate"],
    "one inverter/QN": ["inv5"], "inv5/X": ["gate"],
    "three inverters/Q": ["inv6"], "inv6/X": ["inv7"], "inv7/X": ["inv8"], "inv8/X": [],
    "named logic behind/Q": ["gate9"], "only a port/Q": ["port:out2"],
    "flag_reg/Q": ["inv12"], "mark_reg/QN": ["inv13"],
    "ring of buffers/Q": ["buf10"], "buf10/X": ["inv11"], "inv11/X": ["buf10"],
    "many buffers/Q": [f"buf{n}" for n in range(100, 140)], **{f"buf{n}/X": ["gate"] for n in range(100, 140)},
}
BUFFERS = {"buf2/X": (NAMED, 0.2, 3.0), "buf4/X": (NAMED, 0.7, 5.0), "inv4/X": (NAMED, 0.9, 2.0),
           "buf7/X": (NAMED, 0.5, 9.0), "inv5/X": (NAMED, 0.9, 2.0), "inv8/X": (NAMED, 0.8, 7.0),
           "gate9/X": (NAMED, 0.3, 9.0), "buf139/X": (NAMED, 0.4, 9.5), "inv12/X": (NAMED, 0.2, 4.0),
           "inv13/X": (NAMED, 0.2, 5.0)}
DERIVED = {"cpu/pc[3][0]/QN": (0.1, 8.0), "low side/Q": (0.75, 4.0), "latch/QB": (1.0, 0.0), "quoted/QB": (0.0, 0.0),
           "buffered/Q": (0.2, 3.0), "buffered twice/Q": (0.7, 5.0), "buffered twice/QN": (0.3, 5.0),
           "inverted/QN": (0.9, 2.0), "one inverter/QN": (0.1, 2.0), "three inverters/Q": (0.2, 7.0),
           "three inverters/QN": (0.8, 7.0), "many buffers/Q": (0.4, 9.5),
           "core/tag_reg[5]/QN": (0.8, 3.0), "core/tag_reg[5]/Q": (0.2, 3.0), "core/tag_reg[6]/QN": (0.8, 3.0),
           "a_reg/b_reg/QN": (1.0, 0.0), "inv12/X": (0.8, 4.0), "flag_reg/Q": (0.2, 4.0), "mark_reg/QN": (0.8, 5.0)}
UNNAMED = "Not in the activity file: outputs of 13 of 34 registers, such as three outputs, two bits, " \
          "bank of two bits, state table, gated output"
PROGRAMS = ["/runs/add/ucli.saif", "/runs/sub/ucli.saif"]


def _voltus(tmp_path, activity_from, analyses):
    (tmp_path / "top.v").write_text("module top(input clk); endmodule\n")
    (tmp_path / "project.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.power_tool": "hammer.power.voltus",
        "vlsi.inputs.hierarchical.config_source": "none",
        "vlsi.inputs.power_spec_mode": "empty",
        "vlsi.inputs.mmmc_corners": [{"name": "tt", "type": "extra", "voltage": "1.8 V", "temp": "25 C"}],
        "power.inputs.level": "par",
        "power.inputs.database": "",
        "power.inputs.top_module": "top",
        "power.inputs.input_files": [str(tmp_path / "top.v")],
        "power.inputs.tb_name": "bench",
        "power.inputs.tb_dut": "chip.dut",
        "power.inputs.saifs": PROGRAMS,
        "power.inputs.activity_from": activity_from,
        "power.voltus.analyses": analyses,
    }))
    driver = HammerDriver(HammerDriverOptions(
        environment_configs=[], project_configs=[str(tmp_path / "project.json")],
        log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "obj")))
    assert driver.load_power_tool()
    os.makedirs(driver.power_tool.run_dir, exist_ok=True)
    return driver.power_tool


def _run_in_tcl(script, printed):
    """What the script tells a Voltus that has these registers and forgets their activity at each change."""
    tkinter = pytest.importorskip("tkinter")
    try:
        tcl = tkinter.Tcl()
    except tkinter.TclError as error:
        pytest.skip(f"no Tcl here: {error}")
    calls, programs, given, known, asked = [], [], set(), [], []

    def activity(name, source, duty, rate):
        if not known:
            return "activity_not_set", "", ""
        return "user_defined_activity" if name in given else source, duty, rate and rate * len(programs)

    def get_db(of, attribute, *condition):
        asked.append(of)
        assert of and len(asked) < 10000
        if of == "insts":
            assert (attribute, *condition) == ("-if", ".base_cell.is_flop == true || .base_cell.is_latch == true")
            return tuple(REGISTERS)
        if attribute == ".pins":
            assert condition == ("-if", ".direction == out")
            return tuple(f"pin:{of}/{pin}" for pin in REGISTERS[of])
        if of in REGISTERS and attribute == ".name":
            return of
        assert not of.startswith("port:")
        if attribute in (".inst.base_cell.is_buffer", ".inst.base_cell.is_inverter"):
            return "true" if of.startswith(attribute[19:22]) else "false"
        if attribute == ".inst.pins":
            assert condition == ("-if", ".direction == out")
            return f"pin:{of}/X"
        kind, _, name = of.partition(":")
        if attribute == ".net.loads":
            assert condition == ("-if", ".obj_type == pin")
            return tuple(load for load in BEHIND.get(name, []) if not load.startswith("port:"))
        register, _, pin = name.rpartition("/")
        function, *recorded = REGISTERS[register][pin] if register in REGISTERS else (
            "", *BUFFERS.get(name, ("propagation", 0.5, 100.0)))
        source, duty, rate = activity(name, *recorded)
        return {("pin", ".name"): name,
                ("pin", ".net.name"): NETS.get(name, f"{register}/n_1"),
                ("pin", ".lib_pins"): (f"lib_pin:{name}", f"lib_pin:{name}"),
                ("lib_pin", ".function"): function,
                ("pin", ".net.power_toggle_rate_source"): source,
                ("pin", ".net.power_duty_cycle"): duty,
                ("pin", ".net.power_toggle_rate"): rate}[kind, attribute]

    def command(name, *args):
        if args == ("-reset",):
            given.clear()
            known.clear()
            return
        calls.append(name if name != "set_switching_activity" else args)
        if name == "propagate_activity":
            known.append(True)
        elif name == "read_activity_file":
            known.clear()
            programs.append(args[3])
        elif name == "set_switching_activity":
            known.clear()
            given.add(args[1])

    tcl.createcommand("get_db", get_db)
    for name in ("propagate_activity", "read_activity_file", "report_power", "set_switching_activity"):
        tcl.createcommand(name, lambda *args, name=name: command(name, *args))
    for name in ("set_db", "set_dynamic_power_simulation"):
        tcl.createcommand(name, lambda *args: None)
    tcl.createcommand("puts", printed.append)
    tcl.eval(script)
    assert programs == PROGRAMS
    return calls


@pytest.mark.parametrize("analyses", [["average"], ["activity"]])
def test_an_output_follows_the_net_that_the_rtl_names(tmp_path, analyses) -> None:
    tool = _voltus(tmp_path, "rtl", analyses)
    assert tool.active_power() and tool.average_power()
    printed = []
    calls = _run_in_tcl("\n".join(tool.output), printed)
    assert [line for line in printed if "registers" in line] == [UNNAMED] * 2
    length = len(DERIVED) + 3
    assert len(calls) == 2 * length
    for program, of_program in ((1, calls[:length]), (2, calls[length:])):
        assert of_program[:2] == ["read_activity_file", "propagate_activity"] and of_program[-1] == "report_power"
        assert {call[::2] for call in of_program[2:-1]} == {("-pin", "-duty", "-transition_density")}
        values = {pin: (round(float(duty), 6), float(rate) / program) for _, pin, _, duty, _, rate in of_program[2:-1]}
        assert values == DERIVED


@pytest.mark.parametrize("activity_from, times", [(None, 0), ("rtl", 4)])
def test_only_the_activity_of_the_rtl_leaves_outputs_to_derive(tmp_path, activity_from, times) -> None:
    tool = _voltus(tmp_path, activity_from, ["static", "vectorless", "activity", "average"])
    assert tool.static_power() and tool.active_power() and tool.average_power()
    lines = "\n".join(tool.output).splitlines()
    assert lines.count("set_register_outputs") == times
    assert lines.count("proc set_register_outputs {} {") == bool(times)
    assert len([line for line in lines if line.startswith("read_activity_file -reset -format SAIF ")]) == 4


def test_the_log_warns_once_about_registers_without_activity(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(submit_command, "OUTPUT_WAIT_SECONDS", 0.0)
    tool = _voltus(tmp_path, "rtl", ["average"])
    assert tool.average_power()
    warnings = []
    monkeypatch.setattr(tool.logger, "warning", warnings.append)
    for printed, expected in ((f"read\n{UNNAMED}\r\nread\n{UNNAMED}\r\ndone\n", [
            "The RTL simulation gives no activity for outputs of 13 of 34 registers, such as three outputs, two bits, "
            "bank of two bits, state table, gated output. Voltus guesses their power."]), ("read\ndone\n", [])):
        monkeypatch.setattr(tool, "run_executable", lambda *args, **kwargs: printed)
        warnings.clear()
        tool.run_voltus()
        assert [text for text in warnings if "registers" in text] == expected
