"""A script that a hook names only while it runs is edited, or a run is forced. Whatever ran since, a plain call gives
no result of the time before."""
import argparse
import os
from pathlib import Path

import pytest

from hammer.shell import pd_store_cli
from hammer.vlsi import HammerTool, pd_store, rtl_check
from tests.utils.fake_checkpoint_db import FakeCheckpointDB
from tests.utils.program_flow import RESULT, RESULTS, ProgramFlow

SAVES = {"syn": ("genus.log", "Finished exporting design database to file 'pre_step2'\n"),
         "par": ("innovus.log", "Writing Binary DB to pre_step2/\n")}
ALL = ["step0", "step1", "step2"]


class SharedFlow(ProgramFlow):
    """
    A stage of three steps with a program each. That of step1 reads late.tcl. step2 begins by saving the design as
    pre_step2, with which a run from step2 begins. designs and results are what the team's database keeps.
    """

    def __init__(self, stage: str, root: Path, monkeypatch, capsys) -> None:
        super().__init__(root, monkeypatch, capsys)
        self.stage, self.folder, self.now = stage, self.obj / f"{stage}-rundir", 1000000000
        self.late, self.fails_in, self.raises_in = self.write("late.tcl", "# one\n"), "", ""
        self.sources = f"source {self.late}\n"
        monkeypatch.setattr(rtl_check, "digest_units", lambda *args, **kwargs: ("0" * 64, []))
        monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "1")
        monkeypatch.setenv("HAMMER_PD_CACHE", "1")
        self.designs = FakeCheckpointDB().install(monkeypatch).rows
        self.results: dict = {}
        monkeypatch.setattr(pd_store, "load_stage_blob", self.results.get)
        monkeypatch.setattr(pd_store, "stage_blob_runtime", lambda key: (1.0, 1.0) if key in self.results else None)
        monkeypatch.setattr(pd_store, "store_stage_blob", lambda tag, key, data, **options: self.results.update(
            {key: (tag, data, 1.0, 1.0)}))
        self.steps = [HammerTool.make_step_from_function(self._step(name), name) for name in ALL]

    def _step(self, name: str):
        def run(x: HammerTool) -> bool:
            folder = Path(x.run_dir)
            if not self.ran:
                self.log = folder / f"{SAVES[self.stage][0]}{len(list(folder.glob(SAVES[self.stage][0] + '*'))) or ''}"
                self._add(self.log, f"Started at {self.now}.\n")
                if (folder / f"{self.stage}-output.json").exists():
                    self._add(folder / f"{self.stage}-output.json")
                if name == "step2":
                    self.text = (folder / "pre_step2" / "design").read_text()
            self.ran.append(name)
            if name == self.raises_in:
                raise RuntimeError
            self.script = "# start\n"
            if name == "step1":
                self.script = self.sources
                self.text = self.late.read_text() if self.late.exists() else "# nothing\n"
            elif name == "step2":
                (folder / "pre_step2").mkdir(exist_ok=True)
                self._add(folder / "pre_step2" / "design", self.text, "w")
                self._add(folder / "pre_step2")
                self._add(self.log, SAVES[self.stage][1])
                if self.stage == "par":
                    if (folder / "latest").is_symlink():
                        (folder / "latest").unlink()
                    (folder / "latest").symlink_to("pre_step2")
                    self._add(folder / "latest")
            self.does = "exit 1\n" if name == self.fails_in else "" if name != "step2" else RESULTS.replace(
                "made", "made of " + self.text.strip("# \n"))
            self.start_program(x)
            return name != self.fails_in
        return run

    def start_program(self, x: HammerTool) -> bool:
        self.write("does.sh", self.does)
        return super().start_program(x)

    def _add(self, path: Path, text: str = "", mode: str = "a") -> None:
        if text:
            with path.open(mode) as f:
                f.write(text)
        self.now += 1
        os.utime(path, (self.now, self.now), follow_symlinks=False)

    def go(self, *flags: str, code: int = 0) -> list:
        """The steps that ran."""
        self.ran: list = []
        _, self.out = self.run(self.stage, *flags, code=code)
        return self.ran

    def fails(self, step: str, *flags: str) -> list:
        self.fails_in = step
        ran = self.go(*flags, code=1)
        self.fails_in = ""
        return ran

    def raises(self, step: str, *flags: str) -> list:
        """A run that ends in step before the program of that step starts."""
        self.raises_in = step
        with pytest.raises(RuntimeError):
            self.go(*flags)
        self.raises_in = ""
        return self.ran

    def made_of(self) -> str:
        return (self.folder / RESULT[self.stage]).read_text().split()[-1]


@pytest.fixture(params=["syn", "par"])
def flow(request, tmp_path, monkeypatch, capsys) -> SharedFlow:
    return SharedFlow(request.param, tmp_path / "design", monkeypatch, capsys)


@pytest.mark.parametrize("late", ["there", "missing"])
@pytest.mark.parametrize("then", ["fails", "raises"])
def test_a_design_made_with_a_file_that_only_a_script_names_stays_here(flow, late, then) -> None:
    if late == "missing":
        flow.late.unlink()
    assert flow.fails("step2") == ALL
    assert "Checkpoint pre_step2 stays on this machine" in flow.out
    assert getattr(flow, then)("step2") == ["step2"]
    assert flow.designs == {}


def test_a_failed_run_goes_on_from_the_design_of_the_team(flow) -> None:
    flow.sources = "set later 1\n"
    assert flow.fails("step2") == ALL
    assert len(flow.designs) == 1
    assert flow.fails("step0", "--from_step", "step0") == ["step0"]
    assert flow.go() == ["step2"]
    assert flow.designs == {}


def test_a_design_without_such_files_goes_to_the_team_after_one_with_them(flow) -> None:
    flow.fails("step2")
    flow.settings["my.key"], flow.sources = 1, "set later 1\n"
    assert flow.fails("step2") == ALL
    assert len(flow.designs) == 1


def test_a_design_that_somebody_uploads_says_where_it_fits(flow) -> None:
    said = []
    for sources in "set later 1\n", flow.sources:
        flow.sources = sources
        flow.settings["my.key"] = len(said)
        assert flow.fails("step2") == ALL
        flow.capsys.readouterr()
        options = argparse.Namespace(rundir=str(flow.folder), stage=flow.stage, step=None, key=None, design=None,
                                     module=None, project=None)
        assert pd_store_cli._cmd_checkpoints_push(options) == 0
        said.append("only where those are the same" in flow.capsys.readouterr().out)
    assert said == [False, True]
    assert len(flow.designs) == 2


@pytest.mark.parametrize("between", ["without resuming", "from a step", "up to a step", "nothing"])
@pytest.mark.parametrize("edited", ["before", "after"])
def test_a_plain_call_after_an_edit_uses_no_older_design(flow, monkeypatch, between, edited) -> None:
    flow.fails("step2")
    if edited == "before":
        flow.write("late.tcl", "# two\n")
    with monkeypatch.context() as m:
        if between == "without resuming":
            m.setenv("HAMMER_SUBSTEP_RESUME", "0")
            assert flow.fails("step0") == ["step0"]
        elif between == "from a step":
            assert flow.fails("step0", "--from_step", "step0") == ["step0"]
        elif between == "up to a step":
            assert flow.go("--to_step", "step0") == ["step0"]
    if edited == "after":
        flow.write("late.tcl", "# two\n")
    assert flow.go() == ALL
    assert flow.made_of() == "two"
    assert flow.go() == []


def test_a_run_that_fails_after_an_edit_is_resumed(flow) -> None:
    flow.fails("step2")
    flow.write("late.tcl", "# two\n")
    assert flow.fails("step2") == ALL
    assert flow.go() == ["step2"]
    assert flow.made_of() == "two"


def test_an_edit_of_what_only_an_earlier_failed_run_read_changes_nothing(flow) -> None:
    flow.fails("step2")
    flow.settings["my.key"], sources, flow.sources = 1, flow.sources, "set later 1\n"
    assert flow.go() == ALL
    flow.sources = sources
    flow.write("late.tcl", "# two\n")
    assert flow.go() == []


@pytest.mark.parametrize("ends, step, flags", [
    ("fails", "step0", ()), ("fails", "step2", ()), ("raises", "step0", ()),
    ("fails", "step1", ("--from_step", "step1")), ("raises", "step1", ("--from_step", "step1"))])
def test_a_plain_call_after_a_forced_run_that_failed_takes_no_cached_result(flow, ends, step, flags) -> None:
    flow.sources = "set later 1\n"
    assert flow.go() == ALL
    ran = getattr(flow, ends)(step, "--force", *flags)
    assert ran == ALL[ALL.index(step) if flags else 0:ALL.index(step) + 1]
    assert flow.go() == (["step2"] if step == "step2" else ALL)
    assert flow.go() == []


def test_a_forced_run_that_failed_hides_the_result_of_its_own_settings_only(flow) -> None:
    def go(knob: int) -> list:
        flow.settings["my.knob"] = knob
        return flow.go()
    assert (go(1), go(2)) == (ALL, ALL)
    assert flow.fails("step0", "--force") == ["step0"]
    assert (go(1), go(2)) == ([], ALL)
    assert (go(1), go(2)) == ([], [])
