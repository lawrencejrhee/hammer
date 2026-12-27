import json
import shutil

import pytest

from hammer.par.nop import NopPlaceAndRoute
from hammer.synthesis.mocksynth import MockSynth
from hammer.vlsi import HammerTool, pd_store
from tests.utils.fake_postgres import executable
from tests.utils.program_flow import RESULT, RESULTS, ProgramFlow

SUBMIT = {
    "local": [],
    "lsf": [{"lsf": {"bsub_binary": "submit", "num_cpus": 1, "queue": "q", "extra_args": []}}],
    "slurm": [{"slurm": {"srun_binary": "submit", "num_cpus": 1, "extra_args": []}}],
}


@pytest.fixture
def flow(tmp_path, monkeypatch, capsys) -> ProgramFlow:
    return ProgramFlow(tmp_path / "design", monkeypatch, capsys)


@pytest.mark.parametrize("stage, submit", [(stage, "local") for stage in sorted(RESULT)] + [("par", "lsf"),
                                                                                           ("par", "slurm")])
def test_the_exit_code_and_the_outputs_stay_but_the_stage_is_not_done(flow, monkeypatch, stage, submit) -> None:
    stored = []
    monkeypatch.setenv("HAMMER_PD_CACHE", "1")
    monkeypatch.setattr(pd_store, "load_stage_blob", lambda key: None)
    monkeypatch.setattr(pd_store, "store_stage_blob", lambda stage, *args, **kwargs: stored.append(stage))
    executable(flow.root / "submit", '#!/bin/sh\nwhile [ "${1#*program}" = "$1" ]; do shift; done\nexec sh -c "$*"\n')
    settings = json.loads(json.dumps(SUBMIT[submit]).replace('"submit"', json.dumps(str(flow.root / "submit"))))
    flow.settings.update({"vlsi.submit.command": submit, "vlsi.submit.settings": settings})
    flow.does = RESULTS + "exit 3\n"
    folder = flow.obj / f"{stage}-rundir"
    for _ in range(2):
        starts, out = flow.run(stage)
        assert starts == 1
        assert (f"program ended with exit code 3, so {stage} is not recorded as done and the next call runs it again."
                in out)
        assert (folder / f"{stage}-output.json").exists() and (folder / f"{stage}-output-full.json").exists()
        assert (flow.root / "out.json").exists() and not stored
    flow.does = RESULTS
    starts, out = flow.run(stage)
    assert starts == 1 and "ended with exit code" not in out
    assert len(stored) == (stage in ("syn", "par"))
    assert flow.run(stage)[0] == 0


@pytest.mark.parametrize("stage", ["syn", "par"])
def test_a_program_that_leaves_the_result_of_the_last_run_is_not_done(flow, monkeypatch, stage) -> None:
    """Some tools end with code 0 after an error in their script."""
    stored = []
    monkeypatch.setenv("HAMMER_PD_CACHE", "1")
    monkeypatch.setattr(pd_store, "load_stage_blob", lambda key: None)
    monkeypatch.setattr(pd_store, "store_stage_blob", lambda stage, *args, **kwargs: stored.append(stage))
    flow.run(stage)
    flow.settings["vlsi.my_key"] = "another"
    flow.does = "echo stopped at an error\n"
    for _ in range(2):
        starts, out = flow.run(stage)
        assert (starts, len(stored)) == (1, 1)
        assert (f"{stage} wrote no new {flow.result(stage)}, so {stage} is not recorded as done and the next call runs "
                "it again.") in out
    flow.does = RESULTS
    assert (flow.run(stage)[0], len(stored)) == (1, 2)
    assert flow.run(stage)[0] == 0


@pytest.mark.parametrize("since", ["the project is copied", "everybody may write"])
@pytest.mark.parametrize("stage", ["syn", "par"])
def test_the_result_of_the_last_run_stays_an_old_one(flow, monkeypatch, stage, since) -> None:
    flow.run(stage)
    if since == "the project is copied":
        flow.root = shutil.copytree(flow.root, flow.root.parent / "copy")
        flow.obj = flow.root / "obj"
        monkeypatch.chdir(flow.root)
    else:
        flow.result(stage).chmod(0o666)
    assert flow.run(stage)[0] == 0
    flow.settings["vlsi.my_key"] = "another"
    flow.does = "echo stopped at an error\n"
    for _ in range(2):
        assert f"{stage} wrote no new {flow.result(stage)}" in flow.run(stage)[1]


@pytest.mark.parametrize("ends", ["stops at an error", "ends with an error"])
@pytest.mark.parametrize("stage", ["syn", "par"])
def test_a_netlist_or_layout_that_was_not_written_fails_as_in_an_empty_folder(flow, monkeypatch, stage, ends) -> None:
    stored = []
    monkeypatch.setenv("HAMMER_PD_CACHE", "1")
    monkeypatch.setattr(pd_store, "load_stage_blob", lambda key: None)
    monkeypatch.setattr(pd_store, "store_stage_blob", lambda stage, *args, **kwargs: stored.append(stage))
    flow.script = f"write_result {flow.result(stage)}\n"
    assert flow.run(stage)[0] == 1
    outputs = [flow.result(stage).with_name(f"{stage}-{name}.json") for name in ("output", "output-full")]
    before = [f.stat().st_mtime_ns for f in outputs]
    flow.settings["vlsi.my_key"] = "another"
    flow.does = "echo stopped at an error\n" + "exit 3\n" * (ends == "ends with an error")
    for _ in range(2):
        starts, out = flow.run(stage, code=1)
        assert (starts, len(stored)) == (1, 1) and f"{flow.result(stage)} is still that of an earlier run." in out
        assert [f.stat().st_mtime_ns for f in outputs] == before
    flow.does = RESULTS
    assert [flow.run(stage)[0] for _ in range(2)] == [1, 0]


@pytest.mark.parametrize("written", [True, False, None])
@pytest.mark.parametrize("stage", ["syn", "par"])
def test_a_run_that_ends_before_its_write_step_may_name_the_old_result(flow, monkeypatch, stage, written) -> None:
    """A tool may say whether its run came to the step that writes the netlist or layout."""
    tool, name = {"syn": (MockSynth, "ran_write_outputs"), "par": (NopPlaceAndRoute, "ran_write_design")}[stage]
    flow.script = f"write_result {flow.result(stage)}\n"
    flow.run(stage)
    flow.settings["vlsi.my_key"] = "another"
    flow.does = "echo stopped\n"
    monkeypatch.setattr(tool, name, written, raising=False)
    out = flow.run(stage, code=int(written is not False))[1]
    assert (f"{stage} wrote no new {flow.result(stage)}, so {stage} is not recorded" in out) == (written is False)


@pytest.mark.parametrize("script", [True, False])
@pytest.mark.parametrize("stage", ["syn", "par"])
def test_what_a_failed_run_left_is_no_new_result_either(flow, stage, script) -> None:
    flow.script = f"write_result {flow.result(stage)}\n" * script
    flow.does = RESULTS + "exit 3\n"
    flow.run(stage)
    flow.settings["vlsi.my_key"] = "another"
    flow.does = "echo stopped at an error\n"
    for _ in range(2):
        starts, out = flow.run(stage, code=int(script))
        assert starts == 1 and script == (f"{flow.result(stage)} is still that of an earlier run." in out)
        assert script != (f"{stage} wrote no new {flow.result(stage)}, so {stage} is not recorded as done" in out)


@pytest.mark.parametrize("written", [True, False])
@pytest.mark.parametrize("stage", ["syn", "par"])
def test_every_result_that_the_script_writes_has_to_be_new(flow, monkeypatch, stage, written) -> None:
    """Without the command that writes it, as when a hook takes a step out, an old file may stay."""
    tool, tag = {"syn": (MockSynth, "synthesis"), "par": (NopPlaceAndRoute, "par")}[stage]
    outputs, sdf = tool.export_config_outputs, flow.result(stage).with_name("top.sdf")
    monkeypatch.setattr(tool, "export_config_outputs", lambda x: {**outputs(x), f"{tag}.outputs.sdf_file": str(sdf)})
    commands = [f"write_netlist {flow.result(stage)}\n", f"write_sdf > {sdf}\n"]
    flow.script, flow.does = "".join(commands), RESULTS + "echo made > top.sdf\n"
    assert [flow.run(stage)[0] for _ in range(2)] == [1, 0]
    flow.settings["vlsi.my_key"] = "another"
    flow.script, flow.does = "".join(commands if written else commands[:1]), RESULTS + "echo stopped at an error\n"
    calls = [flow.run(stage) for _ in range(2)]
    assert [starts for starts, _ in calls] == [1, int(written)]
    assert [f"{stage} wrote no new {sdf}, so {stage} is not" in out for _, out in calls] == [written] * 2


@pytest.mark.parametrize("netlist", ["the input itself", "a copy with the time of the input"])
def test_a_netlist_that_always_has_the_same_time_counts(flow, monkeypatch, netlist) -> None:
    if netlist == "the input itself":
        flow.settings["synthesis.inputs"]["input_files"] = [str(flow.root / "top.v")]
        monkeypatch.setattr(MockSynth, "output_files", property(lambda x: x.input_files, lambda x, files: None))
    flow.does = f"cp -p '{flow.root}/top.v' {RESULT['syn']}\n"
    for value in ("one", "another"):
        flow.settings["vlsi.my_key"] = value
        assert (flow.run("syn")[0], flow.run("syn")[0]) == (1, 0)


def test_a_stage_that_starts_no_program_may_leave_its_result(flow, monkeypatch) -> None:
    def nothing(x: HammerTool) -> bool:
        return True
    flow.run("par")
    monkeypatch.setattr(flow, "steps", [HammerTool.make_step_from_function(nothing)])
    flow.settings["vlsi.my_key"] = "another"
    assert "is not recorded as done" not in flow.run("par")[1]
    assert "can skip par" in flow.run("par")[1]


def test_a_run_from_a_later_step_does_not_hide_that_the_next_one_leaves_the_old_result(flow) -> None:
    flow.run("par")
    flow.does = "echo nothing to write\n"
    assert flow.run("par", "--from_step", "start_program")[0] == 1
    flow.settings["vlsi.my_key"] = "another"
    flow.does += "exit 3\n"
    flow.run("par", "--from_step", "start_program")
    flow.does = "echo stopped at an error\n"
    assert "par wrote no new" in flow.run("par")[1]


@pytest.mark.parametrize("name, code, done", [("grep", 1, True), ("zgrep", 1, True), ("diff", 1, True),
                                              ("cmp", 1, True), ("grep", 2, False), ("my_diff", 1, False)])
def test_the_answer_of_a_helper_program_does_not_count(flow, name, code, done) -> None:
    helper = executable(flow.root / name, f"#!/bin/sh\necho start >> {flow.root}/starts.log\n{RESULTS}exit {code}\n")
    flow.command = [str(helper), "ERROR", "program.log"]
    assert flow.run("drc")[0] == 1
    assert flow.run("drc")[0] == int(not done)


def test_the_exit_code_of_a_version_query_does_not_count(flow) -> None:
    flow.command[1:] = ["-v"]
    flow.does = RESULTS + "exit 1\n"
    assert flow.run("drc")[0] == 1
    assert flow.run("drc")[0] == 0
