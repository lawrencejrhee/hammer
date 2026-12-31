import json
from typing import Any

import pytest

from hammer.config import HammerDatabase
from hammer.vlsi import pd_store
from tests.utils.mode_project import age
from tests.utils.program_flow import RESULTS, ProgramFlow

STAGES = ("syn", "par", "drc", "lvs")


class StageFiles(ProgramFlow):
    """A project whose Makefile gives each stage a settings file of its own besides the common one."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.own = {stage: {"my.stage": stage, f"vlsi.inputs.{stage}_note": 1} for stage in STAGES}

    def make(self, stage: str, *flags: str) -> int:
        self.write(f"{stage}.json", json.dumps(self.own[stage]))
        return self.run(stage, "-p", f"{stage}.json", *flags)[0]

    def all(self) -> str:
        """The stages that start a program when all are called in order."""
        return " ".join(stage for stage in STAGES if self.make(stage))


@pytest.fixture
def flow(tmp_path, monkeypatch, capsys) -> StageFiles:
    flow = StageFiles(tmp_path / "design", monkeypatch, capsys)
    assert flow.all() == "syn par drc lvs"
    return flow


def test_nothing_runs_again_in_any_order(flow) -> None:
    assert flow.all() == ""
    assert [flow.make(stage) for stage in reversed(STAGES)] == [0] * 4


@pytest.mark.parametrize("stage, reruns", [
    ("syn", "syn par drc lvs"), ("par", "par drc lvs"), ("drc", "drc"), ("lvs", "lvs"),
])
def test_a_change_in_one_stages_file_runs_it_and_the_later_ones(flow, stage, reruns) -> None:
    flow.own[stage][f"vlsi.inputs.{stage}_note"] = 2
    assert flow.all() == reruns
    assert flow.all() == ""


def test_a_change_in_the_common_file_runs_every_stage(flow) -> None:
    flow.settings["my.common"] = 1
    assert [flow.make(stage) for stage in reversed(STAGES)] == [1] * 4
    assert flow.all() == "par drc lvs", "an earlier stage that runs makes the later ones run again"
    assert flow.all() == ""


@pytest.mark.parametrize("key, reruns", [
    ("synthesis.note", "syn par drc lvs"), ("par.note", "par drc lvs"), ("drc.note", "drc"), ("lvs.note", "lvs"),
])
def test_a_setting_of_one_stage_in_the_common_file_runs_it_and_the_later_ones(flow, key, reruns) -> None:
    flow.settings[key] = 1
    assert flow.all() == reruns
    assert flow.all() == ""


def test_a_setting_that_changes_no_result_runs_nothing(flow) -> None:
    flow.settings["vlsi.error_scan.enabled"] = False
    assert flow.all() == ""


def test_taking_out_an_empty_setting_that_all_stages_got_runs_nothing(flow) -> None:
    flow.own = {stage: {} for stage in STAGES}
    flow.settings["my.empty"] = None
    flow.all()
    assert flow.all() == ""
    del flow.settings["my.empty"]
    assert flow.all() == ""


def test_a_block_below_that_ran_again_marks_every_stage(flow) -> None:
    record = flow.obj / "master_database.json"
    marks = json.loads(record.read_text())
    marks.update({f"{stage}.needsToRerun": "other settings" for stage in STAGES})
    record.write_text(json.dumps(marks))
    assert flow.all() == ""
    record.write_text(json.dumps(marks))
    HammerDatabase().mark_from_stage("syn", str(record))
    assert flow.all() == "syn par drc lvs"


def test_settings_of_an_earlier_run_do_not_count(flow) -> None:
    for value in (2, 1):
        flow.own["syn"]["vlsi.inputs.syn_note"] = value
        assert flow.make("drc") == (value == 1)
        assert flow.make("syn") == 1


@pytest.mark.parametrize("flag", ["--force", "--from_step=start_program"])
def test_later_stages_run_after_an_earlier_one_that_ran_with_the_same_settings(flow, flag) -> None:
    assert flow.make("syn", *flag.split("=")) == 1
    assert flow.make("drc") == 1
    assert flow.make("par") == 1
    assert flow.make("syn") == 0


@pytest.mark.parametrize("stage", STAGES)
def test_a_failed_run_is_repeated_after_other_stages_ran(flow, stage) -> None:
    flow.does = "exit 1\n"
    assert flow.make(stage, "--force") == 1
    flow.does = RESULTS
    other = "lvs" if stage == "drc" else "drc"
    flow.make(other, "--force")
    assert flow.make(stage) == 1
    assert flow.make(stage) == 0


def test_a_stage_that_hammer_mode_ran_is_run_again(flow) -> None:
    flow.settings["vlsi.core.build_system"] = "hammer"
    assert flow.make("syn") == 1
    flow.settings["vlsi.core.build_system"] = "make"
    assert flow.make("syn") == 1


def test_a_deleted_record_runs_everything(flow) -> None:
    (flow.obj / "master_database.json").unlink()
    assert flow.all() == "syn par drc lvs"


def test_a_deleted_result_or_an_edited_input_still_runs_the_stage(flow) -> None:
    flow.result("syn").unlink()
    assert flow.make("syn") == 1
    flow.script = "source ../../more.tcl\n"
    age(flow.write("more.tcl", "one\n"), 60)
    assert flow.make("drc", "--force") == 1
    assert flow.make("lvs", "--force") == 1
    flow.write("more.tcl", "two\n")
    assert (flow.make("drc"), flow.make("lvs")) == (1, 1)


def test_a_record_that_an_older_version_wrote_works_as_before(flow) -> None:
    record = flow.obj / "master_database.json"
    marks = {k: v for k, v in json.loads(record.read_text()).items() if not k.endswith(".needsToRerun.settings")}
    record.write_text(json.dumps(marks))
    assert flow.make("syn") == 1
    assert flow.make("syn") == 0


def test_the_key_of_a_stage_does_not_depend_on_what_its_record_says_about_the_last_run(flow) -> None:
    record = json.loads((flow.obj / "master_database.json").read_text())
    bare = {k: v for k, v in record.items() if ".needsToRerun" not in k}
    assert len(bare) == len(record) - len(HammerDatabase().stageGraph.stageList) - len(STAGES)
    assert pd_store.compute_stage_key(record, "synthesis") == pd_store.compute_stage_key(bare, "synthesis")
