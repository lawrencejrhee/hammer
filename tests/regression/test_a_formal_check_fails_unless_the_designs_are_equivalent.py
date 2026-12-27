import json
import stat

import pytest

from hammer.tech import HammerTechnology
from hammer.vlsi import CLIDriver, HammerTool, submit_command

OUTPUTS = "Primary outputs   {}   {}\n   Mapped   {}   {}\n      Equivalent                 {}\n"
EQUAL = OUTPUTS.format(18, 18, 18, 18, 18)
PARTLY = EQUAL + "State key points   34   34\n      Equivalent   4\n      {}   30\n"
VERDICT = "Dyn-flattened (NEQ): control   control\n\nHierarchical compare : {} \n"
PROVED = EQUAL + VERDICT.format("Equivalent")


@pytest.fixture
def _formal(tmp_path, capsys):
    return lambda *args, **options: _run(tmp_path, capsys, *args, **options)


def _hook(*commands):
    def own_commands(tool: HammerTool) -> bool:
        for command in commands:
            tool.append(command)
        return True
    return own_commands


def _run(tmp_path, capsys, results, status=0, license_level="GXL", args=(), libraries=(), hooks=()):
    """Run the formal action with a stand-in for Conformal; its exit code, its messages and the script it got."""
    for name in ("top.v", "top.mapped.v"):
        (tmp_path / name).write_text("module top(input a, output b); assign b = a; endmodule\n")
    run_dir = tmp_path / "obj" / "formal-rundir"
    run_dir.mkdir(parents=True, exist_ok=True)
    (tmp_path / "results").write_text(results or "")
    lec = tmp_path / "lec"
    write = f"cp {tmp_path}/results {run_dir}/formal_results.rpt\n" if results is not None else ""
    lec.write_text(f"#!/bin/sh\n{write}exit {status}\n")
    lec.chmod(lec.stat().st_mode | stat.S_IXUSR)
    config = tmp_path / "formal.json"
    config.write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.formal_tool": "hammer.formal.conformal",
        "vlsi.inputs.hierarchical.config_source": "none",
        "formal.conformal.conformal_lec_bin": str(lec),
        "formal.conformal.license": license_level,
        "formal.inputs.top_module": "top",
        "formal.inputs.reference_files": [str(tmp_path / "top.v")],
        "formal.inputs.input_files": [str(tmp_path / "top.mapped.v")],
        "vlsi.technology.extra_libraries": [{"library": library} for library in libraries],
    }))
    capsys.readouterr()
    driver = type("_Driver", (CLIDriver,), {"get_extra_formal_hooks": lambda self: list(hooks)})
    with pytest.raises(SystemExit) as end:
        driver().main(args=["formal", "-p", str(config), "-o", str(tmp_path / "out.json"),
                               "--obj_dir", str(tmp_path / "obj"), "--log", str(tmp_path / "log.txt"), *args])
    script = run_dir / "lec.tcl"
    return end.value.code, capsys.readouterr().out, script.read_text().splitlines()


@pytest.mark.parametrize("license_level,results", [
    ("GXL", PROVED), ("XL", PROVED), ("L", EQUAL), ("L", OUTPUTS.format(18, 19, 18, 18, 18))])
def test_equivalent_designs_pass(tmp_path, _formal, license_level, results) -> None:
    code, log, script = _formal(results, license_level=license_level)
    assert code == 0 and "proved the designs equivalent" in log
    assert f"report_statistics > {tmp_path}/obj/formal-rundir/formal_results.rpt" in script


@pytest.mark.parametrize("license_level,results,reason", [
    ("GXL", PARTLY.format("Non-equivalent") + VERDICT.format("Non-equivalent"), "30 Non-equivalent"),
    ("GXL", EQUAL + VERDICT.format("Non-equivalent"), "Non-equivalent"),
    ("GXL", EQUAL + VERDICT.format("Inconclusive"), "Inconclusive"),
    ("GXL", EQUAL, "no verdict about the blocks"),
    ("XL", EQUAL, "no verdict about the blocks"),
    ("L", PARTLY.format("Non-equivalent"), "30 Non-equivalent"),
    ("L", PARTLY.format("Abort"), "30 Abort"),
    ("L", PARTLY.format("Not-compared"), "30 Not-compared"),
    ("L", OUTPUTS.format(18, 16, 16, 16, 16) + "   Unmapped   2   0\n", "2 missing outputs"),
    ("L", "Primary outputs   3   0\n   Unmapped   3   0\n" + PARTLY[len(EQUAL):].replace("{}", "Equivalent"),
     "3 missing outputs"),
    ("L", "", ""),
])
def test_a_comparison_that_proves_too_little_fails_although_the_tool_exits_with_zero(_formal, license_level, results,
                                                                                     reason) -> None:
    code, log, _ = _formal(results, license_level=license_level)
    assert code != 0 and "did not prove the designs equivalent" in log and reason in log


@pytest.mark.parametrize("license_level", ["GXL", "XL", "L"])
def test_the_commands_are_those_of_the_license(tmp_path, _formal, license_level) -> None:
    _, _, script = _formal(PROVED, license_level=license_level)
    small = license_level == "L"
    language = "-systemverilog" if small else "-sva"
    results = f"{tmp_path}/obj/formal-rundir/formal_results.rpt"
    for design, side in ("top.v", "-golden"), ("top.mapped.v", "-revised"):
        command, = [line for line in script if line.startswith(f"read_design {tmp_path}/{design} ")]
        assert command.endswith(f" {language} {side}")
    if small:
        assert script.index("set_system_mode lec") < script.index("add_compared_points -all") < script.index("compare")
    else:
        assert "add_compared_points -all" not in script and "compare" not in script
        order = [i for i, line in enumerate(script) if line.startswith((
            "write_hier_compare_dofile hier_compare.tcl ", "run_hier_compare hier_compare.tcl", "set_system_mode lec"))]
        assert len(order) == 3 and script[order[0]].startswith("write") and script[order[2]] == "set_system_mode lec"
    assert ("set_flatten_model -gated_clock" in script) is small
    assert ("set_analyze_option -auto" in script) is not small
    assert ("report_compare_data" in script) is small
    reports = [f"report_statistics > {results}"] + [f"report_hier_compare_result -all >> {results}"] * (not small)
    assert script[-len(reports) - 1:] == reports + ["exit"]


@pytest.mark.parametrize("status", [139, 6, 0])
def test_a_tool_that_stops_before_the_comparison_fails(tmp_path, _formal, monkeypatch, status) -> None:
    if status == 0:
        monkeypatch.setattr(submit_command, "OUTPUT_WAIT_SECONDS", 0.2)
        monkeypatch.setattr(submit_command, "OUTPUT_POLL_SECONDS", 0.1)
    old = tmp_path / "obj" / "formal-rundir"
    old.mkdir(parents=True)
    (old / "formal_results.rpt").write_text(EQUAL)
    code, log, _ = _formal(None, status=status)
    assert code != 0 and f"before it had compared the designs (exit status {status})" in log


def test_a_run_that_only_reads_the_designs_needs_no_result(_formal) -> None:
    _, log, script = _formal(None, args=["--to_step", "setup_designs"])
    assert any(line.startswith("read_design ") for line in script)
    assert not any(line.startswith("report_statistics") for line in script) and "designs equivalent" not in log
    assert "before it had compared" not in log


def test_library_files_are_read_one_by_one_and_analog_models_become_boxes(tmp_path, _formal, monkeypatch) -> None:
    files = [str(tmp_path / name) for name in ("gates.v", "pads.v", "memory.v")]
    monkeypatch.setattr(HammerTechnology, "read_libs", lambda self, filters, *args, **options: (
        files if [f.tag for f in filters] == ["verilog_sim"] else []))
    _, _, script = _formal(PROVED)
    first = script.index("set_rule_handling RTL7.21 HRC3.3 -warning")
    assert script.index("set_dofile_abort exit") < first
    assert script[first + 1:first + 7] == [
        "set_undefined_cell black_box -both",
        f"read_library {files[0]} -sva -bboxsolver -both",
        f"read_library {files[1]} -sva -bboxsolver -both -append",
        f"read_library {files[2]} -sva -bboxsolver -both -append",
        "set_undefined_cell error -both",
        "set_rule_handling RTL7.21 HRC3.3 -error"]
    assert first + 6 < min(i for i, line in enumerate(script) if line.startswith("read_design "))


@pytest.mark.parametrize("license_level, language", [("GXL", "-sva"), ("XL", "-sva"), ("L", "-systemverilog")])
def test_the_libraries_are_read_in_the_language_of_the_license(tmp_path, _formal, monkeypatch, license_level,
                                                               language) -> None:
    (tmp_path / "cells.v").write_text("")
    monkeypatch.setattr(HammerTechnology, "read_libs", lambda self, *args, **options: [str(tmp_path / "cells.v")])
    _, _, script = _formal(PROVED, license_level=license_level)
    assert f"read_library {tmp_path}/cells.v {language} -bboxsolver -both" in script


def test_what_a_hook_chose_before_the_libraries_counts_again_for_the_designs(_formal) -> None:
    own = ["set_undefined_cell black_box -both", "  set_rule_handling HRC3.3 -warning"]
    hook = HammerTool.make_pre_insertion_hook("setup_designs", _hook("set_log_file own.log\n" + own[0], own[1]))
    _, _, script = _formal(PROVED, hooks=[hook])
    reads = next(i for i, line in enumerate(script) if line.startswith("read_design "))
    last = script.index("set_rule_handling RTL7.21 HRC3.3 -error")
    assert script[last + 1:last + 3] == own and last + 2 < reads
    assert script.count("set_log_file own.log") == 1


def test_hooks_after_the_comparison_count_for_the_result(_formal) -> None:
    hook = HammerTool.make_post_insertion_hook("compare_designs", _hook("analyze_abort -compare"))
    _, _, script = _formal(PROVED, hooks=[hook])
    result = next(i for i, line in enumerate(script) if line.startswith("report_statistics > "))
    assert script.index("analyze_abort -compare") < result


def test_srams_are_compared_by_their_pins(_formal) -> None:
    kinds = {"sram_b": "sram", "sram_a": "sram", "cells": "stdcell"}
    corners = [{"name": name, "provides": [{"lib_type": kind}]} for name, kind in kinds.items() for _ in range(2)]
    _, _, script = _formal(PROVED, libraries=corners + [{"name": "plain"}])
    boxes = [line for line in script if "notranslate" in line]
    assert boxes == ["add_notranslate_modules sram_a sram_b -library -both"]


def test_the_sources_are_read_the_way_synthesis_reads_them(_formal) -> None:
    _, _, script = _formal(PROVED)
    golden = next(i for i, line in enumerate(script) if line.endswith(" -golden") and line.startswith("read_design "))
    for setting in ("set_undriven_signal 0 -golden", "set_flatten_model -seq_constant",
                    "set_rule_handling RTL17 -warning"):
        assert script.index(setting) < golden
    assert not [line for line in script if "notranslate" in line]


def test_a_technology_without_library_models_reads_none(_formal) -> None:
    _, _, script = _formal(PROVED)
    assert not [line for line in script if line.startswith("read_library")]
