import json
import os

import pytest

from hammer.vlsi import HammerDriver, HammerDriverOptions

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
}
DERIVED = {"cpu/pc[3][0]/QN": (0.1, 8.0), "low side/Q": (0.75, 4.0), "latch/QB": (1.0, 0.0), "quoted/QB": (0.0, 0.0)}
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


def _run_in_tcl(script):
    """What the script tells a Voltus that has these registers and forgets their activity at each change."""
    tkinter = pytest.importorskip("tkinter")
    try:
        tcl = tkinter.Tcl()
    except tkinter.TclError as error:
        pytest.skip(f"no Tcl here: {error}")
    calls, programs, given, known = [], [], set(), []

    def get_db(of, attribute, *condition):
        if of == "insts":
            assert (attribute, *condition) == ("-if", ".base_cell.is_flop == true || .base_cell.is_latch == true")
            return tuple(REGISTERS)
        if attribute == ".pins":
            assert condition == ("-if", ".direction == out")
            return tuple(f"pin:{of}/{pin}" for pin in REGISTERS[of])
        kind, _, name = of.partition(":")
        register, _, pin = name.rpartition("/")
        function, source, duty, rate = REGISTERS[register][pin]
        activity = ("activity_not_set", "", "") if not known else (
            "user_defined_activity" if name in given else source, duty, rate and rate * len(programs))
        return {("pin", ".name"): name,
                ("pin", ".lib_pins"): (f"lib_pin:{name}", f"lib_pin:{name}"),
                ("lib_pin", ".function"): function,
                ("pin", ".net.power_toggle_rate_source"): activity[0],
                ("pin", ".net.power_duty_cycle"): activity[1],
                ("pin", ".net.power_toggle_rate"): activity[2]}[kind, attribute]

    def command(name, *args):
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
    for name in ("puts", "set_db", "set_dynamic_power_simulation"):
        tcl.createcommand(name, lambda *args: None)
    tcl.eval(script)
    assert programs == PROGRAMS
    return calls


@pytest.mark.parametrize("analyses", [["average"], ["activity"]])
def test_the_inverted_output_follows_the_one_that_the_rtl_names(tmp_path, analyses) -> None:
    tool = _voltus(tmp_path, "rtl", analyses)
    assert tool.active_power() and tool.average_power()
    calls = _run_in_tcl("\n".join(tool.output))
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
    assert lines.count("set_inverted_outputs") == times
    assert lines.count("proc set_inverted_outputs {} {") == bool(times)
    assert len([line for line in lines if line.startswith("read_activity_file -reset -format SAIF ")]) == 4
