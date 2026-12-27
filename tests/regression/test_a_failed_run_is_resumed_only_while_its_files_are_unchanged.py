import os
import shutil
import time
from pathlib import Path
from typing import List

import pytest

from hammer.vlsi import HammerTool, rtl_check, substep_resume
from tests.utils.program_flow import RESULT, RESULTS, ProgramFlow

FAILS = "exit 1\n"


class ResumableFlow(ProgramFlow):
    """
    A stage whose step1 sources floor.tcl. As Genus and Innovus do, it begins a log of its own at each start and saves
    the design after step1. When its program ends with an error, the stage fails.
    """

    def __init__(self, stage: str, *args) -> None:
        super().__init__(*args)
        self.stage, self.folder = stage, self.obj / f"{stage}-rundir"
        self.ran: List[str] = []
        self.sourced, self.last_part = "floor.tcl", "report_area > area.rpt\n"
        self.write("floor.tcl", "# one\n")
        self.time = 1000000000

        def step1(x: HammerTool) -> bool:
            self.begin_log(Path(x.run_dir))
            self.ran.append("step1")
            self.script += f"source {self.root}/{self.sourced}\n"
            return True

        def step2(x: HammerTool) -> bool:
            self.come_to("step2", Path(x.run_dir))
            self.script += self.last_part
            return True

        def finish(x: HammerTool) -> bool:
            self.start_program(x)
            return os.path.exists(os.path.join(x.run_dir, RESULT[stage]))
        self.steps = [HammerTool.make_step_from_function(step) for step in (step1, step2, finish)]

    def begin_log(self, folder: Path) -> None:
        self.found_design = (folder / "pre_step2").exists()
        for name in (substep_resume.MARKER_NAME, f"{self.stage}-output.json"):
            self.add(folder / name)
        name = "genus.log" if self.stage == "syn" else "innovus.log"
        self.log = folder / f"{name}{len(list(folder.glob(name + '*'))) or ''}"
        self.add(self.log, f"Started at {self.time}.\n")

    def come_to(self, step: str, folder: Path) -> None:
        if self.ran:
            self.save_design(folder, step)
        else:
            self.begin_log(folder)
        self.ran.append(step)

    def save_design(self, folder: Path, step: str) -> None:
        saved = folder / f"pre_{step}"
        if self.stage == "syn":
            self.add(saved, "design\n")
            self.add(self.log, f"Finished exporting design database to file 'pre_{step}'\n")
            return
        saved.mkdir(exist_ok=True)
        self.add(saved / "db", "design\n")
        self.add(saved)
        self.add(self.log, f"Writing Binary DB to pre_{step}/\n")
        if (folder / "latest").is_symlink():
            (folder / "latest").unlink()
        (folder / "latest").symlink_to(f"pre_{step}")
        self.add(folder / "latest")

    def add(self, path: Path, text: str = "") -> None:
        """Files get rising times in the order of the flow, whatever the computer's clock does."""
        if text:
            with path.open("a") as f:
                f.write(text)
        self.time += 1
        if path.exists():
            os.utime(path, (self.time, self.time), follow_symlinks=False)

    def go(self, *flags: str, code: int = 0) -> List[str]:
        """The steps that ran; the last of a run starts the program."""
        self.ran, self.script = [], ""
        starts, self.out = self.run(self.stage, *flags, code=code)
        assert starts == bool(self.ran)
        return self.ran

    def killed(self) -> None:
        """A run whose program ends Hammer with kill -9."""
        child = os.fork()
        if not child:
            try:
                self.go()
            finally:
                os._exit(1)
        assert os.WIFSIGNALED(os.waitpid(child, 0)[1])
        self.time += 100


@pytest.fixture(params=["syn", "par"])
def flow(request, tmp_path, monkeypatch, capsys) -> ResumableFlow:
    monkeypatch.setattr(rtl_check, "digest_units", lambda *args, **kwargs: ("0" * 64, []))
    return ResumableFlow(request.param, tmp_path / "design", monkeypatch, capsys)


def test_a_failed_run_goes_on_until_a_file_that_it_read_is_edited(flow) -> None:
    flow.does = FAILS
    assert flow.go(code=1) == ["step1", "step2"]
    assert flow.go(code=1) == ["step2"]
    flow.write("floor.tcl", "# two\n")
    flow.does = RESULTS
    assert flow.go() == ["step1", "step2"]
    assert (f"{flow.root}/floor.tcl has changed since the last {flow.stage} run, so {flow.stage} starts from its "
            "first step. To go on from a later step all the same, use --from_step.") in flow.out
    assert flow.go() == []


def test_a_resumed_run_counts_with_the_files_that_the_failed_run_read(flow) -> None:
    flow.does = FAILS
    flow.go(code=1)
    flow.does = RESULTS
    assert flow.go() == ["step2"]
    assert flow.go() == []
    flow.write("floor.tcl", "# two\n")
    assert flow.go() == ["step1", "step2"]
    assert "starts from its first step" not in flow.out
    assert flow.go() == []


@pytest.mark.parametrize("second, third", [("two", "three"), ("one", "two")])
def test_a_script_that_each_run_writes_anew_in_its_run_folder_does_not_count(flow, second, third) -> None:
    flow.last_part = "source made.tcl\n"
    flow.does = "echo one > made.tcl\n" + RESULTS
    flow.go()
    flow.settings["vlsi.my_key"] = "another"
    flow.does = f"rm {RESULT[flow.stage]}; echo {second} > made.tcl\n" + FAILS
    assert flow.go(code=1) == ["step1", "step2"]
    flow.does = f"echo {third} > made.tcl\n" + RESULTS
    assert flow.go() == ["step2"]
    assert flow.go() == []


@pytest.mark.parametrize("change", ["gone", "new"])
def test_a_failed_run_starts_over_when_a_file_that_it_wanted_is_gone_or_new(flow, monkeypatch, change) -> None:
    """Also on a computer whose clock is behind that of its file server."""
    clock = time.time_ns
    monkeypatch.setattr(time, "time_ns", lambda: clock() - 3600 * 10 ** 9)
    flow.last_part = "if {[file exists ../../late.tcl]} {source ../../late.tcl}\n"
    flow.does = FAILS
    flow.go(code=1)
    if change == "gone":
        (flow.root / "floor.tcl").unlink()
    else:
        flow.write("late.tcl", "# one\n")
    flow.does = RESULTS
    assert flow.go() == ["step1", "step2"]
    name = {"gone": "floor.tcl", "new": "late.tcl"}[change]
    assert f"{flow.root}/{name} is {change} since the last {flow.stage} run, so {flow.stage} starts from" in flow.out
    assert flow.go() == []


def test_a_script_that_a_failed_run_made_for_itself_may_be_gone(flow, monkeypatch, tmp_path) -> None:
    """Also on a computer whose clock is ahead of that of its file server."""
    clock = time.time_ns
    monkeypatch.setattr(time, "time_ns", lambda: clock() + 3600 * 10 ** 9)
    made = tmp_path / "made.tcl"

    def make(x: HammerTool) -> bool:
        made.write_text("# made\n")
        return True
    flow.steps.insert(0, HammerTool.make_step_from_function(make))
    flow.last_part = f"source {made}\n"
    flow.does = FAILS
    flow.go(code=1)
    made.unlink()
    flow.does = RESULTS
    assert flow.go() == ["step2"]
    assert flow.go() == []


@pytest.mark.parametrize("folder", ["", "copy"])
def test_a_run_from_a_later_step_does_not_hide_an_edit_of_what_the_earlier_steps_read(flow, folder) -> None:
    here = [f"--{flow.stage}_rundir", str(flow.root / folder)] if folder else []
    flow.go()
    if folder:
        shutil.copytree(flow.folder, flow.root / folder, symlinks=True)
    else:
        flow.write("floor.tcl", "# two\n")
    assert flow.go("--from_step", "step2", *here) == ["step2"]
    flow.write("floor.tcl", "# two\n")
    assert flow.go(*here) == ["step1", "step2"]


def test_a_failed_run_from_a_later_step_does_not_hide_an_edit_either(flow) -> None:
    """Both steps read the file that is edited."""
    flow.last_part = f"source {flow.root}/{flow.sourced}\n"
    flow.go()
    flow.write("floor.tcl", "# two\n")
    flow.does = f"rm {RESULT[flow.stage]}\n" + FAILS
    assert flow.go("--from_step", "step2", code=1) == ["step2"]
    flow.does = RESULTS
    assert flow.go() == ["step1", "step2"]
    assert flow.go() == []


def test_an_edit_counts_also_after_a_run_that_was_not_to_resume(flow, monkeypatch) -> None:
    flow.does = FAILS
    flow.go(code=1)
    flow.write("floor.tcl", "# two\n")
    monkeypatch.setenv("HAMMER_SUBSTEP_RESUME", "0")
    assert flow.go(code=1) == ["step1", "step2"]
    monkeypatch.delenv("HAMMER_SUBSTEP_RESUME")
    flow.does = RESULTS
    assert flow.go() == ["step2"]


def test_a_run_from_a_later_step_may_leave_the_result_as_it_was(flow) -> None:
    flow.go()
    flow.does = "echo nothing to write\n"
    assert flow.go("--from_step", "step2") == ["step2"]
    assert flow.go() == []


def test_a_failed_run_is_not_resumed_after_an_edit_that_a_run_in_another_folder_has_read(flow) -> None:
    flow.does = FAILS
    flow.go(code=1)
    flow.write("floor.tcl", "# two\n")
    flow.does = RESULTS
    assert flow.go(f"--{flow.stage}_rundir", str(flow.root / "trial")) == ["step1", "step2"]
    assert flow.go() == ["step1", "step2"]


def test_an_edit_of_what_only_a_run_in_another_folder_read_leaves_the_checkpoints(flow) -> None:
    flow.does = FAILS
    flow.go(code=1)
    flow.does = RESULTS
    flow.sourced = "trial.tcl"
    flow.write("trial.tcl", "# one\n")
    assert flow.go(f"--{flow.stage}_rundir", str(flow.root / "trial")) == ["step1", "step2"]
    flow.write("trial.tcl", "# two\n")
    assert flow.go() == ["step2"]


@pytest.mark.parametrize("resume", ["1", "0"])
def test_an_edit_clears_the_checkpoints_also_while_no_failed_run_is_resumed(flow, monkeypatch, resume) -> None:
    cleared = []
    monkeypatch.setattr(substep_resume, "clear_checkpoint_db", lambda driver, tag, **options: cleared.append(options))
    monkeypatch.setenv("HAMMER_SUBSTEP_RESUME", resume)
    flow.does = FAILS
    flow.go(code=1)
    flow.write("floor.tcl", "# two\n")
    assert flow.go(code=1) == ["step1", "step2"]
    assert cleared == [{"rundir": str(flow.folder)}]
    assert flow.found_design


@pytest.mark.parametrize("last", ["failed", "good"])
def test_an_old_copy_of_a_failed_run_does_not_go_on(flow, last) -> None:
    flow.does = FAILS
    flow.go(code=1)
    old = shutil.copytree(flow.folder, flow.root / "old", symlinks=True)
    flow.write("floor.tcl", "# two\n")
    flow.does = RESULTS if last == "good" else FAILS
    assert flow.go(code=int(last == "failed")) == ["step1", "step2"]
    shutil.rmtree(flow.folder)
    old.rename(flow.folder)
    flow.does = RESULTS
    assert flow.go() == ["step1", "step2"]
    assert flow.go() == []


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs a second process to kill")
def test_a_run_goes_on_after_hammer_was_killed_while_the_program_wrote_its_reports(flow) -> None:
    flow.last_part += "if {[file exists ../../made.tcl]} {source ../../made.tcl}\n"
    flow.does = RESULTS + "echo 1 > area.rpt\n"
    flow.go()
    flow.settings["vlsi.my_key"] = "another"
    flow.does = f"rm {RESULT[flow.stage]}; echo 2 > area.rpt; echo '# made' > ../../made.tcl; kill -9 $PPID\n"
    flow.killed()
    flow.does = RESULTS
    assert flow.go() == ["step2"]


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs a second process to kill")
def test_a_killed_run_starts_over_after_an_edit(flow) -> None:
    flow.does = "kill -9 $PPID\n"
    flow.killed()
    flow.write("floor.tcl", "# two\n")
    flow.does = RESULTS
    assert flow.go() == ["step1", "step2"]
