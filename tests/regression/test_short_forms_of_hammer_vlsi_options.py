import re
from typing import Any, Callable, Dict

import pytest

from hammer.vlsi import CLIDriver

# The long options that may be shortened to any beginning that only one of them has, with the setting each one fills.
OPTIONS = {
    "--environment_config": "environment_config",
    "--project_config": "configs",
    "--log": "log",
    "--obj_dir": "obj_dir",
    "--syn_rundir": "syn_rundir",
    "--par_rundir": "par_rundir",
    "--drc_rundir": "drc_rundir",
    "--lvs_rundir": "lvs_rundir",
    "--sim_rundir": "sim_rundir",
    "--power_rundir": "power_rundir",
    "--formal_rundir": "formal_rundir",
    "--timing_rundir": "timing_rundir",
    "--start_before_step": "from_step",
    "--from_step": "from_step",
    "--start_after_step": "after_step",
    "--after_step": "after_step",
    "--stop_after_step": "to_step",
    "--to_step": "to_step",
    "--stop_before_step": "until_step",
    "--until_step": "until_step",
    "--only_step": "only_step",
    "--output": "output",
    "--verilog": "verilog",
    "--firrtl": "firrtl",
    "--top": "top",
    "--cad-files": "cad_files",
}
FLAGS = ("--dump-history", "--no-dump-history", "--help")


@pytest.fixture
def parsed(monkeypatch) -> Callable[..., Dict[str, Any]]:
    """The settings that differ from a call without options, for the given options of hammer-vlsi."""
    calls = []
    monkeypatch.setattr(CLIDriver, "run_main_parsed", lambda self, args: calls.append(args) or 0)
    monkeypatch.setattr("subprocess.check_output", lambda *args, **kwargs: b"hammer-shell appears to be on the path")

    def parse(*options: str) -> Dict[str, Any]:
        for argv in ([*options, "syn"], ["syn"]):
            with pytest.raises(SystemExit) as cm:
                CLIDriver().main(args=argv)
            assert cm.value.code == 0, options
        plain = calls.pop()
        return {key: value for key, value in calls.pop().items() if value != plain[key]}
    return parse


def test_every_beginning_that_only_one_option_has_means_that_option(parsed) -> None:
    for option, setting in OPTIONS.items():
        for short in (option[:end] for end in range(3, len(option) + 1)):
            if [name for name in (*OPTIONS, *FLAGS) if name.startswith(short)] == [option] or short == option:
                for argv in ((short, "x"), (f"{short}=x",)):
                    assert parsed(*argv) in ({setting: "x"}, {setting: ["x"]}), argv


@pytest.mark.parametrize("option, expected", [
    ("--sim_t=asm", {"sim_tests": ["asm"]}),
    ("--forc", {"force": True}),
    ("--loc", {"local": True}),
    ("--dump", {"dump_history": True}),
])
def test_the_other_options_have_short_forms_too(parsed, option, expected) -> None:
    assert parsed(option) == expected


def test_the_help_shows_the_full_names_only(parsed, capsys) -> None:
    with pytest.raises(SystemExit):
        CLIDriver().main(args=["--help"])
    assert re.findall(r"--(?:si|sim|sim_|fo|for|lo)\b", capsys.readouterr().out) == []
