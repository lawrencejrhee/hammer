import json
import os
import shutil
import sys
from pathlib import Path
from typing import List, Tuple

import pytest

from hammer.drc.nop import NopDRC
from hammer.lvs.nop import NopLVS
from hammer.par.mockpar import MockPlaceAndRoute
from hammer.synthesis.mocksynth import MockSynth
from hammer.tech import HammerTechnology
from hammer.vlsi import CLIDriver, HammerTool, pd_store, rtl_check, substep_resume
from tests.utils.mode_project import Project, age, settle

FULL = {"syn": ["step1", "step2", "step3", "step4"], "par": ["power_straps", "get_ilms"], "drc": ["start", "check"],
        "lvs": ["start", "check"]}
RAN: List[str] = []


def _step(name: str, action=lambda tool: None):
    def step(tool: HammerTool) -> bool:
        RAN.append(name)
        action(tool)
        return True
    step.__name__ = name
    return step


def _recording(name: str, real):
    def step(self) -> bool:
        RAN.append(name)
        return real(self)
    step.__name__ = name
    return step


@pytest.fixture(autouse=True)
def stored(monkeypatch) -> List[str]:
    """The stages that were stored in a PD cache that is on and never has a copy."""
    for name in ("HAMMER_AIRFLOW_DESIGN", "HAMMER_AIRFLOW_RUN_ID", "AIRFLOW_CTX_DAG_RUN_ID", "HAMMER_SUBSTEP_RESUME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "0")
    monkeypatch.setenv("HAMMER_PD_CACHE", "1")
    monkeypatch.setenv("HAMMER_PD_CACHE_LEDGER", "0")
    monkeypatch.setattr(rtl_check, "digest_units", lambda *args, **kwargs: ("0" * 64, []))
    stages: List[str] = []
    monkeypatch.setattr(pd_store, "load_stage_blob", lambda key: None)
    monkeypatch.setattr(pd_store, "store_stage_blob", lambda stage, *args, **kwargs: stages.append(stage))
    for tool, stage in ((MockSynth, "syn"), (MockPlaceAndRoute, "par")):
        for name in FULL[stage]:
            monkeypatch.setattr(tool, name, _recording(name, getattr(tool, name)))
    RAN.clear()
    return stages


class Flow:
    """syn and par with the mock tools, and a drc and an lvs of the two steps start and check."""

    def __init__(self, tmp_path: Path, capsys, monkeypatch, build_system="make", check=lambda tool: None) -> None:
        self.tmp, self.obj, self.capsys = tmp_path, tmp_path / "obj", capsys
        steps = [HammerTool.make_step_from_function(step) for step in (_step("start"), _step("check", check))]
        for tool in (NopDRC, NopLVS):
            monkeypatch.setattr(tool, "steps", property(lambda self: list(steps)), raising=False)
        for name in ("top.v", "top.gds"):
            (tmp_path / name).write_text("module dummy(input a, output b); assign b = a; endmodule\n")
            age(tmp_path / name, 3600)
        (tmp_path / "mock").mkdir()
        (tmp_path / "config.json").write_text(json.dumps({
            "vlsi.core.technology": "hammer.technology.nop",
            "vlsi.core.build_system": build_system,
            "vlsi.core.synthesis_tool": "hammer.synthesis.mocksynth",
            "vlsi.core.par_tool": "hammer.par.mockpar",
            "vlsi.core.drc_tool": "hammer.drc.nop",
            "vlsi.core.lvs_tool": "hammer.lvs.nop",
            "vlsi.inputs.hierarchical.config_source": "none",
            "synthesis.inputs.top_module": "dummy",
            "synthesis.inputs.input_files": [str(tmp_path / "top.v")],
            "synthesis.mocksynth.temp_folder": str(tmp_path / "mock"),
            "par.inputs.top_module": "dummy",
            "par.inputs.input_files": [str(tmp_path / "top.v")],
            "drc.inputs.top_module": "dummy",
            "drc.inputs.layout_file": str(tmp_path / "top.gds"),
            "lvs.inputs.top_module": "dummy",
            "lvs.inputs.layout_file": str(tmp_path / "top.gds"),
            "lvs.inputs.schematic_files": [str(tmp_path / "top.v")],
        }))

    def run(self, stage: str, *flags: str, driver=CLIDriver) -> Tuple[int, List[str], str]:
        """The exit code, the steps that ran and what was printed."""
        RAN.clear()
        self.capsys.readouterr()
        with pytest.raises(SystemExit) as end:
            driver().main(args=[stage, *flags, "-p", str(self.tmp / "config.json"), "-o", str(self.tmp / "out.json"),
                                "--obj_dir", str(self.obj), "--log", str(self.tmp / "log.txt")])
        return end.value.code, list(RAN), self.capsys.readouterr().out

    def outputs(self, stage: str) -> List[Path]:
        return [self.obj / f"{stage}-rundir" / f"{stage}-output{full}.json" for full in ("", "-full")]

    def older_than_the_inputs(self, stage: str) -> bool:
        inputs = os.path.getmtime(self.tmp / "top.v")
        old = {os.path.getmtime(path) < inputs for path in self.outputs(stage)}
        assert len(old) == 1
        return old.pop()

    def to_rerun(self, stage: str) -> bool:
        return json.loads((self.obj / "master_database.json").read_text())[f"{stage}.needsToRerun"]


STOPS = [("syn", "--to_step", "step2", 2), ("syn", "--until_step", "step3", 2), ("syn", "--only_step", "step1", 1),
         ("par", "--to_step", "power_straps", 1), ("drc", "--to_step", "start", 1), ("lvs", "--only_step", "start", 1)]


@pytest.mark.parametrize("stage, option, step, count", STOPS)
def test_a_stopped_run_leaves_the_outputs_of_hammer_mode_and_is_not_done(tmp_path, capsys, monkeypatch, stored, stage,
                                                                          option, step, count) -> None:
    f = Flow(tmp_path, capsys, monkeypatch)
    for times in (1, 2):
        code, ran, out = f.run(stage, option, step)
        assert (code, ran) == (0, FULL[stage][:count]), out
        assert f"A step option stopped {stage} early, so it is not recorded as done." in out
        assert "STAGE FAILED" not in out
        assert f.older_than_the_inputs(stage) and f.to_rerun(stage) and len(stored) < times
        stopped = [path.read_text() for path in f.outputs(stage) + [tmp_path / "out.json"]]
        code, ran, out = f.run(stage)
        assert (code, ran) == (0, FULL[stage]), out
        assert not f.older_than_the_inputs(stage) and not f.to_rerun(stage)
        assert f.run(stage)[:2] == (0, [])

    shutil.rmtree(tmp_path / "obj")
    shutil.rmtree(tmp_path / "mock")
    f = Flow(tmp_path, capsys, monkeypatch, "hammer")
    assert f.run(stage, option, step)[:2] == (0, FULL[stage][:count])
    assert not f.older_than_the_inputs(stage)
    texts = [path.read_text() for path in f.outputs(stage) + [tmp_path / "out.json"]]
    assert [text.replace('"hammer"', '"make"') for text in texts] == stopped


@pytest.mark.parametrize("stage, option, step, count", STOPS)
def test_only_a_stopped_syn_or_par_fails_its_airflow_task(tmp_path, capsys, monkeypatch, stage, option, step,
                                                          count) -> None:
    monkeypatch.setenv("HAMMER_AIRFLOW_RUN_ID", "manual__1")
    f = Flow(tmp_path, capsys, monkeypatch)
    code, ran, out = f.run(stage, option, step)
    fails = stage in ("syn", "par")
    assert (code, ran) == (int(fails), FULL[stage][:count]), out
    assert f"Run {stage} again without step options to finish it." in out and f.to_rerun(stage)
    assert [path.exists() for path in f.outputs(stage)] == [not fails] * 2


def test_a_stopped_run_replaces_the_files_of_another_user(tmp_path, capsys, monkeypatch) -> None:
    """Only the owner of a file may give it an old time."""
    f = Flow(tmp_path, capsys, monkeypatch)
    f.run("par")
    theirs = set()
    for path in f.outputs("par"):
        os.link(path, tmp_path / path.name)
        theirs.add(path.stat().st_ino)
    set_time = os.utime

    def utime(path, *args, **kwargs):
        if os.stat(path).st_ino in theirs:
            raise PermissionError(1, "Operation not permitted", path)
        set_time(path, *args, **kwargs)
    monkeypatch.setattr(os, "utime", utime)
    code, ran, out = f.run("par", "--to_step", "power_straps")
    assert (code, ran) == (0, ["power_straps"]), out
    assert f.older_than_the_inputs("par") and not list((f.obj / "par-rundir").glob("*.part"))


@pytest.mark.parametrize("stage", ["syn", "par", "drc", "lvs"])
def test_a_stop_after_the_last_step_is_a_full_run(tmp_path, capsys, monkeypatch, stage) -> None:
    f = Flow(tmp_path, capsys, monkeypatch)
    code, ran, out = f.run(stage, "--to_step", FULL[stage][-1])
    assert (code, ran) == (0, FULL[stage]) and "A step option stopped" not in out
    assert not f.older_than_the_inputs(stage) and not f.to_rerun(stage)
    assert f.run(stage)[:2] == (0, [])


@pytest.mark.parametrize("step, wrote", [("step3", True), ("step4", False)])
def test_a_plugin_that_says_whether_it_wrote_its_outputs_is_believed(tmp_path, capsys, monkeypatch, step,
                                                                    wrote) -> None:
    monkeypatch.setattr(MockSynth, "ran_write_outputs", wrote, raising=False)
    f = Flow(tmp_path, capsys, monkeypatch)
    assert f.run("syn", "--to_step", step)[0] == 0
    assert f.older_than_the_inputs("syn") is f.to_rerun("syn") is not wrote
    assert f.run("syn", "--force")[0] == 0
    assert not f.older_than_the_inputs("syn") and not f.to_rerun("syn")


SAYS = {"syn": (MockSynth, "ran_write_outputs"), "par": (MockPlaceAndRoute, "ran_write_design")}


def _save_design(tool: HammerTool) -> None:
    (Path(tool.run_dir) / "pre_last").write_text("the design before last")


class HookAtTheEnd(CLIDriver):
    """Every stage has a hook named last behind the last step of its plugin."""

    def get_extra_synthesis_hooks(self):
        return [HammerTool.make_post_insertion_hook(FULL["syn"][-1], _step("last", _save_design))]

    def get_extra_par_hooks(self):
        return [HammerTool.make_post_insertion_hook(FULL["par"][-1], _step("last", _save_design))]

    def get_extra_drc_hooks(self):
        return [HammerTool.make_post_insertion_hook("check", _step("last"))]

    get_extra_lvs_hooks = get_extra_drc_hooks


@pytest.mark.parametrize("option", ["--from_step", "--after_step", "--only_step"])
@pytest.mark.parametrize("stage", sorted(SAYS))
def test_a_hook_behind_the_outputs_runs_again_by_itself(tmp_path, capsys, monkeypatch, stage, option) -> None:
    tool, flag = SAYS[stage]
    step = FULL[stage][-1] if option == "--after_step" else "last"
    f = Flow(tmp_path, capsys, monkeypatch)
    monkeypatch.setattr(tool, flag, True, raising=False)
    assert f.run(stage, driver=HookAtTheEnd)[:2] == (0, FULL[stage] + ["last"])
    monkeypatch.setattr(tool, flag, False)
    code, ran, out = f.run(stage, option, step, driver=HookAtTheEnd)
    assert (code, ran) == (0, ["last"]) and "A step option stopped" not in out
    assert not f.older_than_the_inputs(stage) and not f.to_rerun(stage)
    assert f.run(stage, driver=HookAtTheEnd)[:2] == (0, [])

    assert f.run(stage, "--only_step", FULL[stage][0], driver=HookAtTheEnd)[0] == 0
    assert f.older_than_the_inputs(stage) and f.to_rerun(stage)
    assert "A step option stopped" in f.run(stage, option, step, driver=HookAtTheEnd)[2]
    assert f.older_than_the_inputs(stage) and f.to_rerun(stage)


@pytest.mark.parametrize("stage", sorted(SAYS))
def test_a_stage_whose_last_steps_change_its_outputs_is_not_done(tmp_path, capsys, monkeypatch, stage) -> None:
    """As with the ILMs of Innovus, which it names only when the run itself wrote them."""
    tool, flag = SAYS[stage]
    monkeypatch.setattr(tool, flag, False, raising=False)
    f = Flow(tmp_path, capsys, monkeypatch)
    f.run(stage, driver=HookAtTheEnd)
    real = tool.fill_outputs

    def fill_outputs(self) -> bool:
        done = real(self)
        setattr(self, *{"syn": ("output_files", []), "par": ("output_gds", "")}[stage])
        return done
    monkeypatch.setattr(tool, "fill_outputs", fill_outputs)
    code, ran, out = f.run(stage, "--from_step", "last", driver=HookAtTheEnd)
    assert (code, ran) == (0, ["last"]) and "A step option stopped" in out
    assert f.older_than_the_inputs(stage) and f.to_rerun(stage)


@pytest.mark.parametrize("origin", ["project", "technology", "tool"])
@pytest.mark.parametrize("stage", ["drc", "lvs"])
def test_a_hook_behind_the_last_step_belongs_to_a_full_drc_or_lvs(tmp_path, capsys, monkeypatch, stage,
                                                                  origin) -> None:
    hooks = [HammerTool.make_post_insertion_hook("check", _step("last"))]
    if origin == "technology":
        monkeypatch.setattr(HammerTechnology, f"get_tech_{stage}_hooks", lambda self, tool_name: hooks)
    elif origin == "tool":
        monkeypatch.setattr({"drc": NopDRC, "lvs": NopLVS}[stage], "get_tool_hooks", lambda self: hooks)
    driver = HookAtTheEnd if origin == "project" else CLIDriver
    f = Flow(tmp_path, capsys, monkeypatch)
    for option, step, count in (("--to_step", "check", 2), ("--until_step", "last", 2), ("--to_step", "last", 3)):
        code, ran, out = f.run(stage, option, step, driver=driver)
        assert (code, ran) == (0, (FULL[stage] + ["last"])[:count]), out
        assert f.older_than_the_inputs(stage) is f.to_rerun(stage) is (count == 2)


@pytest.mark.parametrize("hook, steps", [(HammerTool.make_pre_insertion_hook("check", _step("mine")),
                                          ["start", "mine", "check"]),
                                         (HammerTool.make_replacement_hook("check", _step("mine")),
                                          ["start", "mine"])], ids=["before the last step", "instead of it"])
def test_a_drc_to_the_last_step_that_is_left_is_a_full_run(tmp_path, capsys, monkeypatch, hook, steps) -> None:
    class Driver(CLIDriver):
        def get_extra_drc_hooks(self):
            return [hook]
    f = Flow(tmp_path, capsys, monkeypatch)
    for step in steps:
        code, ran, out = f.run("drc", "--to_step", step, driver=Driver)
        assert (code, ran) == (0, steps[:steps.index(step) + 1]), out
        assert f.to_rerun("drc") is (step != steps[-1])


@pytest.mark.parametrize("stage, option", [("syn", "step2"), ("par", "power_straps"), ("drc", "start")])
def test_a_stopped_run_ends_like_a_full_one_otherwise(tmp_path, capsys, monkeypatch, stage, option) -> None:
    """The function that a driver calls after a run, the history file, and the databases for other machines."""
    pushed = []
    monkeypatch.setattr(substep_resume, "push_checkpoint_db", lambda driver, tag, *args, **kwargs: pushed.append(tag))

    class Driver(CLIDriver):
        def __init__(self) -> None:
            action = {"syn": "synthesis"}.get(stage, stage)
            create = getattr(self, f"create_{action}_action")
            setattr(self, f"{action}_action", create([], post_run_func=lambda driver: RAN.append("after the run")))
            super().__init__()
    f = Flow(tmp_path, capsys, monkeypatch)
    code, ran, out = f.run(stage, "--dump-history", "--to_step", option, driver=Driver)
    assert (code, ran[-1]) == (0, "after the run") and f.to_rerun(stage), out
    assert (f.obj / f"{stage}-rundir" / f"{stage}-output-history.yml").exists()
    assert pushed == {"syn": ["synthesis"], "par": ["par"]}.get(stage, [])


def test_the_run_after_a_stopped_one_goes_on_from_its_checkpoint(tmp_path, capsys, monkeypatch) -> None:
    def write_db(tool: HammerTool) -> None:
        (Path(tool.run_dir) / "pre_step2").write_text("the design before step2")
        (Path(tool.run_dir) / "genus.log").write_text("Finished exporting design database to file 'pre_step2'\n")

    class Driver(CLIDriver):
        def get_extra_synthesis_hooks(self):
            return [HammerTool.make_pre_insertion_hook("step2", _step("write_db", write_db))]
    f = Flow(tmp_path, capsys, monkeypatch)
    assert f.run("syn", "--to_step", "step2", driver=Driver)[:2] == (0, ["step1", "write_db", "step2"])
    code, ran, out = f.run("syn", driver=Driver)
    assert (code, ran) == (0, FULL["syn"][1:]), out
    assert "resuming from step 'step2'" in out


@pytest.mark.parametrize("fail_on, code", [([], 0), (["IMPSP-2021"], 1)])
def test_the_error_scan_looks_at_a_stopped_run_too(tmp_path, capsys, monkeypatch, fail_on, code) -> None:
    def write_log(tool: HammerTool) -> None:
        (Path(tool.run_dir) / "genus.log").write_text("**ERROR: (IMPSP-2021): Could not legalize 1 instance.\n")

    class Driver(CLIDriver):
        def get_extra_synthesis_hooks(self):
            return [HammerTool.make_pre_insertion_hook("step1", _step("write_log", write_log))]
    f = Flow(tmp_path, capsys, monkeypatch)
    config = json.loads((tmp_path / "config.json").read_text())
    (tmp_path / "config.json").write_text(json.dumps({**config, "vlsi.error_scan.fail_on": fail_on}))
    end, ran, out = f.run("syn", "--to_step", "step2", driver=Driver)
    assert (end, ran) == (code, ["write_log", "step1", "step2"]), out
    assert "its tool log has 1 ERROR line(s) (top: IMPSP-2021 x1)" in out
    assert ("failing the synthesis stage" in out) is bool(fail_on) and f.to_rerun("syn")


@pytest.mark.parametrize("stage, tool, step", [("syn", MockSynth, "step2"), ("par", MockPlaceAndRoute, "power_straps")])
def test_a_failed_tool_is_no_planned_stop(tmp_path, capsys, monkeypatch, stage, tool, step) -> None:
    monkeypatch.setattr(tool, step, _recording(step, lambda self: False))
    f = Flow(tmp_path, capsys, monkeypatch)
    for target, count in ((step, FULL[stage].index(step) + 1), ("nosuch", 0)):
        code, ran, out = f.run(stage, "--to_step", target)
        assert (code, ran) == (1, FULL[stage][:count]) and f.to_rerun(stage), out
        assert "tool did not succeed" in out and "stopped" not in out


@pytest.mark.parametrize("stage", ["drc", "lvs"])
def test_step_options_start_an_unchanged_drc_and_lvs(tmp_path, capsys, monkeypatch, stage) -> None:
    f = Flow(tmp_path, capsys, monkeypatch)
    assert f.run(stage)[:2] == (0, FULL[stage])
    assert f.run(stage)[:2] == (0, [])
    assert f.run(stage, "--from_step", "check")[:2] == (0, ["check"])
    assert not f.older_than_the_inputs(stage) and f.run(stage)[:2] == (0, [])
    code, ran, out = f.run(stage, "--from_step", "nosuch")
    assert (code, ran) == (1, []) and "'nosuch' specified by --from/after/to/until_step does not exist" in out


def test_only_the_report_of_a_stopped_lvs_run_itself_gives_a_verdict(tmp_path, capsys, monkeypatch) -> None:
    def check(tool: HammerTool) -> None:
        (Path(tool.run_dir) / "lvs_results.rpt").write_text("OVERALL COMPARISON RESULTS\n\n  #   INCORRECT   #\n")
    f = Flow(tmp_path, capsys, monkeypatch, check=check)
    verdict = "LVS report verdict is INCORRECT"
    code, ran, out = f.run("lvs")
    assert (code, ran) == (1, ["start", "check"]) and verdict in out
    code, ran, out = f.run("lvs", "--to_step", "start")
    assert (code, ran) == (0, ["start"]) and verdict not in out
    for driver in (CLIDriver, HookAtTheEnd):
        code, ran, out = f.run("lvs", "--to_step", "check", driver=driver)
        assert (code, ran) == (1, ["start", "check"]) and verdict in out


def test_an_lvs_run_that_compares_nothing_shows_no_verdict_of_an_earlier_one(tmp_path, capsys, monkeypatch) -> None:
    reports = ["OVERALL COMPARISON RESULTS\n\n  #   CORRECT   #\n"]

    def check(tool: HammerTool) -> None:
        for text in reports:
            (Path(tool.run_dir) / "lvs_results.rpt").write_text(text)
    f = Flow(tmp_path, capsys, monkeypatch, check=check)
    verdict = "LVS report verdict: CORRECT"
    assert verdict in f.run("lvs")[2]
    reports.clear()
    code, ran, out = f.run("lvs", "--from_step", "start")
    assert (code, ran) == (0, ["start", "check"]) and verdict not in out


@pytest.mark.skipif(sys.platform == "win32" or shutil.which("make") is None, reason="needs make")
def test_make_goes_on_after_a_stopped_syn_and_finishes_it_the_next_time(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "make")
    p.type("make buildfile")
    settle(p.root)
    p.type("make syn HAMMER_EXTRA_ARGS='--to_step step2'")
    mock = tmp_path / "mock"
    assert sorted(f.stem for f in mock.iterdir()) == FULL["syn"][:2]
    p.type("make syn")
    assert sorted(f.stem for f in mock.iterdir()) == FULL["syn"]
    p.type("make syn")
    assert p.runs() == ["run_synthesis sledge"] * 2
