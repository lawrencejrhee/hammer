"""What a skipped stage hands on to the next one is what its last run left, in the folder where that is now."""
import errno
import json
import os
import shutil

import pytest

from hammer.config import HammerDatabase
from hammer.par.nop import NopPlaceAndRoute
from hammer.synthesis.mocksynth import MockSynth
from hammer.vlsi import cli_driver, pd_store, rtl_check
from tests.utils.program_flow import RESULT, ProgramFlow

TAG = {"syn": "synthesis", "par": "par", "drc": "drc", "lvs": "lvs"}


@pytest.fixture
def flow(tmp_path, monkeypatch, capsys) -> ProgramFlow:
    monkeypatch.setattr(rtl_check, "digest_units", lambda *args, **kwargs: ("0" * 64, []))
    return ProgramFlow(tmp_path / "design", monkeypatch, capsys)


def _handed_on(flow: ProgramFlow, stage: str) -> dict:
    """What the last call of the stage gave as its output. The two files in its run folder say the same."""
    run_dir = flow.obj / f"{stage}-rundir"
    output = json.loads((flow.root / "out.json").read_text())
    full = json.loads((run_dir / f"{stage}-output-full.json").read_text())
    assert json.loads((run_dir / f"{stage}-output.json").read_text()) == output
    assert {key: full[key] for key in output if ".outputs." in key} == \
        {key: value for key, value in output.items() if ".outputs." in key}
    return output


@pytest.mark.parametrize("way", ["copied", "moved", "pulled"])
@pytest.mark.parametrize("stage", ["syn", "par"])
def test_a_skip_in_another_folder_hands_on_the_results_there(flow, monkeypatch, stage, way) -> None:
    assert flow.run(stage)[0] == 1
    old, new = flow.root, flow.root.parent / "another place"
    script = flow.obj / f"{stage}-rundir" / "generated-scripts" / "open_chip"
    script.parent.mkdir()
    script.write_text(f"cd {flow.obj}/{stage}-rundir\n")
    if way == "pulled":
        shutil.copytree(old, new, ignore=shutil.ignore_patterns("*-rundir", ".*-last-run.json"))
        pd_store.untar_to_directory(pd_store.tar_directory(flow.obj / f"{stage}-rundir"), new / "obj")
    else:
        shutil.copytree(old, new) if way == "copied" else shutil.move(str(old), str(new))
    flow.root, flow.obj = new, new / "obj"
    monkeypatch.chdir(new)
    starts, out = flow.run(stage)
    output = _handed_on(flow, stage)
    result = {"syn": "synthesis.outputs.output_files", "par": "par.outputs.output_gds"}[stage]
    assert (starts, output[result]) == (0, [str(flow.result(stage))] if stage == "syn" else str(flow.result(stage)))
    assert (flow.obj / f"{stage}-rundir" / "generated-scripts" / "open_chip").read_text() == \
        f"cd {flow.obj}/{stage}-rundir\n"
    assert f"{flow.obj}/{stage}-rundir was made in another place, so the paths in its files now name this one." in out
    starts, out = flow.run(stage)
    assert (starts, _handed_on(flow, stage)) == (0, output) and "was made in another place" not in out


def test_the_inputs_are_those_that_the_stage_was_given(flow, monkeypatch) -> None:
    source = str(flow.write("src/more.v", "module more(); endmodule\n"))
    flow.settings["synthesis.inputs"]["input_files"].append(source)
    assert flow.run("syn")[0] == 1
    old, new = flow.root, flow.root.parent / "another place"
    shutil.copytree(old, new)
    flow.root, flow.obj = new, new / "obj"
    monkeypatch.chdir(new)
    assert flow.run("syn")[0] == 0
    output = _handed_on(flow, "syn")
    assert output["synthesis.outputs.output_files"] == [str(flow.result("syn"))]
    assert output["synthesis.inputs.input_files"] == ["top.v", source]


def test_inputs_out_of_the_run_folder_of_another_project_stay_as_they_are(flow) -> None:
    blocks = [str(flow.write(f"../blocks/obj/syn-rundir/b{i}.v", f"module b{i}(); endmodule\n")) for i in range(4)]
    flow.settings["synthesis.inputs"]["input_files"] += blocks
    assert flow.run("syn")[0] == 1
    output = _handed_on(flow, "syn")
    assert output["synthesis.inputs.input_files"] == ["top.v", *blocks]
    starts, out = flow.run("syn")
    assert (starts, _handed_on(flow, "syn")) == (0, output) and "was made in another place" not in out


@pytest.mark.parametrize("stage", ["syn", "par"])
def test_make_runs_a_stage_again_that_left_an_old_result(flow, monkeypatch, stage) -> None:
    """make goes by the time of <stage>-output-full.json, and resuming by that of <stage>-output.json."""
    tool, sdf = {"syn": MockSynth, "par": NopPlaceAndRoute}[stage], flow.result(stage).with_name("top.sdf")
    outputs, does = tool.export_config_outputs, flow.does
    monkeypatch.setattr(tool, "export_config_outputs",
                        lambda x: {**outputs(x), f"{TAG[stage]}.outputs.sdf_file": str(sdf)})
    files = [sdf.with_name(f"{stage}-{name}.json") for name in ("output", "output-full")]
    flow.script, flow.does = f"write_sdf > {sdf}\n", does + "echo made > top.sdf\n"
    flow.run(stage)
    assert min(f.stat().st_mtime for f in files) > 86400
    flow.settings["vlsi.my_key"] = "another"
    flow.does = does + "echo stopped at an error\n"
    assert f"{stage} wrote no new {sdf}" in flow.run(stage)[1]
    assert [f.stat().st_mtime for f in files] == [86400] * 2
    flow.does = does + "echo made > top.sdf\nexit 3\n"
    flow.run(stage)
    assert files[0].stat().st_mtime == 86400 < files[1].stat().st_mtime


@pytest.mark.parametrize("stage", ["syn", "par"])
def test_a_full_disk_leaves_the_older_output_files(flow, monkeypatch, stage) -> None:
    flow.run(stage)
    files = [flow.result(stage).with_name(f"{stage}-{name}.json") for name in ("output", "output-full")]
    before = [(f.read_text(), f.stat().st_mtime_ns) for f in files]
    flow.settings["vlsi.my_key"] = "another"

    def full(path, *_) -> None:
        open(path, "w").close()
        raise OSError(errno.ENOSPC, "No space left on device")
    with monkeypatch.context() as patch:
        patch.setattr("hammer.vlsi.cli_driver.dump_config_to_json_file", full)
        with pytest.raises(OSError):
            flow.run(stage)
    assert [(f.read_text(), f.stat().st_mtime_ns) for f in files] == before
    assert [flow.run(stage)[0] for _ in range(2)] == [1, 0]


@pytest.mark.parametrize("stage", ["syn", "par"])
def test_two_runs_of_a_stage_at_the_same_time_both_write_their_output_files(flow, monkeypatch, stage) -> None:
    dump, pids = cli_driver.dump_config_to_json_file, []

    def while_another_run_ends(path, config) -> None:
        dump(path, config)
        if not pids:
            pids.append(os.getpid())
            with monkeypatch.context() as patch:
                patch.setattr(os, "getpid", lambda: pids[0] + 1)
                flow.run(stage, "--force")
    monkeypatch.setattr(cli_driver, "dump_config_to_json_file", while_another_run_ends)
    flow.run(stage)
    assert flow.starts() == 2
    _handed_on(flow, stage)
    assert not list(flow.result(stage).parent.glob("*.part"))


@pytest.mark.parametrize("stage", ["syn", "par", "drc", "lvs"])
def test_the_outputs_are_there_before_the_record_says_done(flow, monkeypatch, stage) -> None:
    assert flow.run(stage)[0] == 1
    flow.settings[f"{TAG[stage]}.inputs"]["top_module"] = "other"
    commit = HammerDatabase.commit_master_database

    def killed_right_after(self) -> None:
        commit(self)
        raise KeyboardInterrupt
    with monkeypatch.context() as patch:
        patch.setattr(HammerDatabase, "commit_master_database", killed_right_after)
        with pytest.raises(KeyboardInterrupt):
            flow.run(stage)
    before = flow.starts()
    assert before == 2 and flow.run(stage)[0] == 0
    assert _handed_on(flow, stage)[f"{TAG[stage]}.inputs.top_module"] == "other"
    assert (flow.obj / f"{stage}-rundir" / RESULT[stage]).exists()
