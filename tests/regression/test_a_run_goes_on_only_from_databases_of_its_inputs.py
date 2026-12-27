"""A run folder can hold databases of other inputs and of other programs. A plain run starts from none of them."""
import json
import os
import shutil

import pytest

from hammer.vlsi import pd_cache, substep_resume
from tests.utils.step_databases import STEPS, SynFlow, full


@pytest.fixture
def flow(tmp_path, monkeypatch) -> SynFlow:
    return SynFlow(tmp_path, monkeypatch)


def _fails(flow, step, *flags, knob=1) -> None:
    flow.dies_in = step
    assert flow.syn(*flags, knob=knob) == 1
    flow.dies_in = ""


@pytest.fixture
def killed(monkeypatch):
    """Like _fails, but Hammer is killed and cannot note that its tool has ended."""
    def run(flow, step, *flags, knob=1) -> None:
        with monkeypatch.context() as m:
            m.setattr(substep_resume, "record_end", lambda *args: None, raising=False)
            _fails(flow, step, *flags, knob=knob)
    return run


def _passes(flow, first, knob=1) -> None:
    """The next plain run starts at step first and makes a result of its own inputs only."""
    assert flow.syn(knob=knob) == 0
    assert flow.runs[-1] == STEPS[STEPS.index(first):]
    assert flow.result() == full(knob)


def _another_program(flow, *steps) -> None:
    """Another program runs the tool in the run folder with other inputs."""
    flow.open_log()
    for step in steps:
        flow.save(step, full(9)[:STEPS.index(step)])


class TestOtherInputs:
    def test_a_failed_run_goes_on_from_its_own_databases(self, flow) -> None:
        assert flow.syn() == 0
        _fails(flow, "step3", knob=2)
        _passes(flow, "step3", knob=2)

    def test_a_run_that_failed_before_its_first_database_starts_over(self, flow) -> None:
        assert flow.syn() == 0
        _fails(flow, "step1", knob=2)
        _passes(flow, "step1", knob=2)

    @pytest.mark.parametrize("step", ["step1", "step3"])
    def test_a_run_with_the_first_inputs_again_starts_over(self, flow, step) -> None:
        _fails(flow, "step4")
        _fails(flow, step, knob=2)
        _passes(flow, "step1")

    @pytest.mark.parametrize("first", ["", "step2"], ids=["after a longer log", "after a shorter log"])
    def test_a_tool_that_writes_its_log_anew_goes_on_from_its_own_databases(self, flow, first) -> None:
        def open_log() -> None:
            flow.log = flow.rundir / "genus.log"
            flow.log.write_text(f"started at {flow.now}\n")

        flow.open_log = open_log
        flow.dies_in = first
        flow.syn()
        _fails(flow, "step3", knob=2)
        _passes(flow, "step3", knob=2)

    def test_a_clock_that_was_set_back_changes_nothing(self, flow) -> None:
        assert flow.syn() == 0
        flow.now -= 100000
        _fails(flow, "step3", knob=2)
        _passes(flow, "step3", knob=2)

    def test_a_database_that_somebody_puts_back_while_the_tool_runs_never_counts(self, flow) -> None:
        """The clock was set back a little, so that the times of both runs overlap."""
        assert flow.syn() == 0
        shutil.copy2(flow.rundir / "pre_step3", flow.root / "kept")

        def put_back(step) -> bool:
            if step != "step3":
                return True
            shutil.copy2(flow.root / "kept", flow.rundir / "pre_step3")
            _writes_on(flow, flow.rundir / "pre_step3")
            return False

        flow.now -= 8
        flow.can_run = put_back
        assert flow.syn(knob=2) == 1
        flow.can_run = lambda step: True
        times = [(flow.rundir / name).stat().st_mtime for name in ("pre_step2", "pre_step3", "genus.log1")]
        assert times == sorted(set(times))
        _passes(flow, "step2", knob=2)

    def test_the_marker_lists_their_databases_as_burned(self, flow, killed) -> None:
        def burned() -> list:
            return sorted(json.loads((flow.rundir / substep_resume.MARKER_NAME).read_text())["burned"])

        _fails(flow, "step4")
        _fails(flow, "step1", knob=2)
        assert burned() == ["step2", "step3", "step4"]
        _fails(flow, "step3", knob=2)
        assert burned() == ["step4"]
        killed(flow, "step3", knob=2)
        assert burned() == ["step4"]

    def test_databases_of_a_run_with_unknown_inputs_never_count(self, flow, monkeypatch) -> None:
        def unknown(*args):
            raise RuntimeError("cannot read a file")

        _fails(flow, "step3")
        with monkeypatch.context() as m:
            m.setattr(pd_cache, "_build_cache_key", unknown)
            _fails(flow, "step4", knob=2)
        _passes(flow, "step1")

    @pytest.mark.parametrize("has_log", [True, False], ids=["with a log", "without a log"])
    def test_an_earlier_run_never_counts_when_the_marker_cannot_be_written(self, flow, killed, monkeypatch,
                                                                           has_log) -> None:
        killed(flow, "step1")
        if not has_log:
            flow.log.unlink()
        with monkeypatch.context() as m:
            m.setattr(substep_resume, "write_marker", lambda *args: None)
            _fails(flow, "step3", knob=2)
        _passes(flow, "step1")

    def test_an_earlier_run_never_counts_when_the_run_folder_cannot_be_listed(self, flow, killed, monkeypatch) -> None:
        def broken(*args):
            raise OSError("Stale file handle")

        killed(flow, "step1")
        with monkeypatch.context() as m:
            m.setattr(substep_resume, "_tool_logs", broken, raising=False)
            _fails(flow, "step3", knob=2)
        _passes(flow, "step1")


class TestTheSameInputs:
    def test_a_repeated_run_that_fails_goes_on_from_its_newest_database(self, flow) -> None:
        """Not from a later step of the run before, which is still there."""
        assert flow.syn() == 0
        master = flow.root / "obj" / "master_database.json"
        master.write_text(json.dumps(dict(json.loads(master.read_text()), **{"syn.needsToRerun": True})))
        _fails(flow, "step3")
        assert flow.runs[-1] == ["step1", "step2", "step3"]
        _passes(flow, "step3")

    def test_a_run_from_the_first_step_leaves_the_databases_of_the_run_before_behind(self, flow, monkeypatch) -> None:
        _fails(flow, "step4")
        with monkeypatch.context() as m:
            m.setenv("HAMMER_SUBSTEP_RESUME", "0")
            _fails(flow, "step1")
        _passes(flow, "step1")


class TestForceAndStartSteps:
    def test_force_starts_afresh(self, flow) -> None:
        _fails(flow, "step4")
        _fails(flow, "step1", "--force")
        _passes(flow, "step1")

    @pytest.mark.parametrize("flags", [("--from_step", "step3"), ("--after_step", "step2")], ids=["from", "after"])
    def test_what_a_start_from_other_inputs_wrote_never_counts(self, flow, flags) -> None:
        assert flow.syn() == 0
        _fails(flow, "step4", *flags, knob=2)
        assert flow.runs[-1] == ["step3", "step4"]
        _passes(flow, "step1", knob=2)

    @pytest.mark.parametrize("flags", [("--from_step", "step3"), ("--after_step", "step2")], ids=["from", "after"])
    def test_what_a_start_from_the_same_inputs_wrote_counts(self, flow, flags) -> None:
        _fails(flow, "step3")
        _fails(flow, "step4", *flags)
        _passes(flow, "step4")

    def test_a_start_step_in_a_finished_run_counts_too(self, flow) -> None:
        assert flow.syn() == 0
        _fails(flow, "step4", "--from_step", "step3")
        _passes(flow, "step4")

    @pytest.mark.parametrize("flags", [("--from_step", "step2"), ("--after_step", "step1")], ids=["from", "after"])
    def test_databases_after_the_start_step_never_count(self, flow, flags) -> None:
        """They belong to the run that somebody replaces by going back to an earlier step."""
        _fails(flow, "step4")
        _fails(flow, "step2", *flags)
        assert flow.runs[-1] == ["step2"]
        _passes(flow, "step2")


class TestOtherPrograms:
    def test_their_databases_never_count(self, flow) -> None:
        _fails(flow, "step3")
        _another_program(flow, "step2", "step3", "step4")
        _passes(flow, "step1")

    def test_a_database_they_left_alone_still_counts(self, flow) -> None:
        _fails(flow, "step4")
        _another_program(flow, "step4")
        _passes(flow, "step3")

    @pytest.mark.parametrize("knob, age", [(9, 1), (10, 0)], ids=["of the same size", "of the same time"])
    def test_a_database_copied_in_with_its_old_time_never_counts(self, flow, knob, age) -> None:
        _fails(flow, "step4")
        _copy_in(flow, "step4", knob, age)
        _passes(flow, "step3")


class TestKilledHammer:
    def test_a_killed_run_goes_on_from_its_own_databases(self, flow, killed) -> None:
        assert flow.syn(knob=2) == 0
        killed(flow, "step3")
        _passes(flow, "step3")

    def test_a_killed_resume_that_got_further_is_resumed_again(self, flow, killed) -> None:
        _fails(flow, "step2")
        killed(flow, "step4")
        assert flow.runs[-1] == ["step2", "step3", "step4"]
        _passes(flow, "step4")

    @pytest.mark.parametrize("step", ["step1", "step3"])
    def test_databases_of_another_program_never_count(self, flow, killed, step) -> None:
        killed(flow, step)
        _another_program(flow, "step2", "step3", "step4")
        _passes(flow, "step1")

    def test_a_look_at_a_database_changes_nothing(self, flow, killed) -> None:
        """Whoever opens a database with the tool in the run folder makes a log there. This one is genus.log10."""
        _fails(flow, "step1")
        for _ in range(8):
            flow.open_log()
        killed(flow, "step3")
        flow.open_log()
        assert flow.log.name == "genus.log10"
        _passes(flow, "step3")

    def test_a_database_copied_in_with_its_old_time_never_counts(self, flow, killed) -> None:
        killed(flow, "step4")
        _copy_in(flow, "step4")
        _passes(flow, "step3")

    def test_a_database_copied_in_never_counts_in_a_copy_of_the_run_folder(self, flow, killed) -> None:
        """cp -a gives every file a new change time, and here it copies the log last."""
        killed(flow, "step4")
        _copy_in(flow, "step4")
        original = flow.root / "original"
        flow.rundir.rename(original)
        shutil.copytree(original, flow.rundir, ignore=shutil.ignore_patterns(flow.log.name))
        shutil.copy2(original / flow.log.name, flow.log)
        while flow.log.stat().st_ctime <= (flow.rundir / "pre_step4").stat().st_ctime:
            shutil.copy2(original / flow.log.name, flow.log)
        _passes(flow, "step1")

    def test_a_killed_run_goes_on_in_a_folder_that_was_moved(self, flow, killed) -> None:
        killed(flow, "step4")
        (flow.root / "obj").rename(flow.root / "elsewhere")
        (flow.root / "elsewhere").rename(flow.root / "obj")
        _passes(flow, "step4")

    @pytest.mark.parametrize("begun", ["", "Finished exporting design data"], ids=["", "in the middle of a line"])
    def test_nothing_counts_while_the_tool_of_an_earlier_run_still_writes(self, flow, killed, begun) -> None:
        killed(flow, "step3")
        earlier = flow.log
        with open(earlier, "a") as f:
            f.write(begun)

        def go_on(step) -> bool:
            if step == "step2":
                (flow.rundir / "pre_step4").write_text(" ".join(full()[:3]))
                with open(earlier, "a") as f:
                    f.write("Finished exporting design database to file 'pre_step4' for 'top'\n"[len(begun):])
            return True

        flow.can_run = go_on
        _fails(flow, "step3", knob=2)
        flow.can_run = lambda step: True
        _passes(flow, "step1", knob=2)

    def test_a_log_that_cannot_be_read_changes_nothing(self, flow, killed) -> None:
        flow.rundir.mkdir(parents=True)
        (flow.rundir / "genus.log").symlink_to("gone")
        killed(flow, "step3")
        _passes(flow, "step3")

    def test_the_last_words_of_the_tool_of_an_earlier_run_change_nothing(self, flow, killed) -> None:
        killed(flow, "step3")
        earlier = flow.log

        def end(step) -> bool:
            if step == "step2":
                with open(earlier, "a") as f:
                    f.write("Abnormal exit.\n")
            return True

        flow.can_run = end
        _fails(flow, "step3", knob=2)
        flow.can_run = lambda step: True
        _passes(flow, "step3", knob=2)


def _writes_on(flow, after) -> None:
    """The tool writes more into its log, later than the last change of the file after."""
    while True:
        with open(flow.log, "a") as f:
            f.write("report_timing\n")
        if flow.log.stat().st_ctime > after.stat().st_ctime:
            break
    flow.stamp(flow.log)


def _copy_in(flow, step, knob=9, age=1) -> None:
    """cp -a of a database of other inputs over the one in the run folder, which is age seconds younger."""
    ours = flow.rundir / f"pre_{step}"
    theirs = flow.root / f"pre_{step}"
    theirs.write_text(" ".join(full(knob)[:STEPS.index(step)]))
    os.utime(theirs, (ours.stat().st_mtime - age, ours.stat().st_mtime - age))
    shutil.copy2(theirs, ours)
    while ours.stat().st_ctime <= flow.log.stat().st_ctime:
        shutil.copy2(theirs, ours)


class Par:
    """par as Innovus writes it: the log names a database before it is written, a folder is written again in place, and
    the latest link then points at it."""

    def __init__(self, rundir, monkeypatch) -> None:
        self.rundir = rundir
        self.now = 1000000
        for name, value in (("PD_CACHE", "0"), ("DB_CHECKPOINTS", "0"), ("SUBSTEP_RESUME", "1")):
            monkeypatch.setenv(f"HAMMER_{name}", value)
        monkeypatch.setattr(substep_resume, "_stage_key", lambda driver, tag: self.key)

    def run(self, key, *steps, start=None, half=None, written=(), then=lambda: None) -> None:
        """A run that fails after it wrote the databases of steps, or in the write of half."""
        self.key = key
        substep_resume.record_attempt(None, "par", str(self.rundir), None, start, log_name="innovus.log")
        self.log = self.rundir / f"innovus.log{len(list(self.rundir.glob('innovus.log*'))) or ''}"
        self.log.write_text(f"started at {self.now}\n")

        def tool() -> tuple:
            for step in steps:
                self.write(step)
                self.link(f"pre_{step}")
            if half is not None:
                self.write(half, written)
            then()
            return False, {}

        assert pd_cache.cache_or_run(None, "par", str(self.rundir), "par-output.json", tool) == (False, {})

    def write(self, step, files=("netlist", "placement")) -> None:
        with open(self.log, "a") as f:
            f.write(f"Writing Binary DB to pre_{step}/ in single-threaded mode...\n")
        folder = self.rundir / f"pre_{step}"
        own_time = folder.stat().st_mtime if folder.exists() else None
        folder.mkdir(exist_ok=True)
        for name in files:
            (folder / name).write_text(f"{name} of {self.key}")
            self.stamp(folder / name)
        self.stamp(folder, own_time)
        self.stamp(self.log)

    def link(self, name) -> None:
        latest = self.rundir / "latest"
        if latest.is_symlink():
            latest.unlink()
        latest.symlink_to(name)
        self.stamp(latest)

    def stamp(self, path, time=None) -> None:
        self.now += 10
        os.utime(path, (time or self.now, time or self.now), follow_symlinks=False)

    def next_start(self):
        """The step whose database the next run starts from."""
        plan = substep_resume.plan_resume(None, "par", str(self.rundir), "par-output.json", "innovus.log")
        return plan and plan["step"]


class TestDatabaseFolders:
    @pytest.fixture
    def par(self, tmp_path, monkeypatch) -> Par:
        par = Par(tmp_path, monkeypatch)
        par.run("K1", "place", "route")
        assert par.next_start() == "route"
        return par

    def test_a_folder_written_again_in_place_is_a_new_database(self, par) -> None:
        par.run("K2", "place")
        assert par.next_start() == "place"

    def test_a_link_made_again_to_the_same_folder_is_a_new_link(self, par) -> None:
        par.run("K2", "place", "route")
        assert par.next_start() == "route"

    def test_a_folder_counts_that_was_written_after_the_last_line_of_the_log(self, par) -> None:
        def write_slowly() -> None:
            file = par.rundir / "pre_route" / "placement"
            while file.stat().st_ctime <= par.log.stat().st_ctime:
                os.utime(file, (par.now, par.now))
            par.link("pre_route")

        par.run("K2", "place", "route", then=write_slowly)
        assert par.next_start() == "route"

    def test_a_copy_that_drops_the_fractions_of_a_second_counts(self, par) -> None:
        par.now += 0.5
        par.run("K2", "place")
        for path in (par.log, par.rundir / "latest", *par.rundir.glob("pre_place/*")):
            time = int(path.lstat().st_mtime)
            assert time < path.lstat().st_mtime
            os.utime(path, (time, time), follow_symlinks=False)
        assert par.next_start() == "place"

    def test_a_folder_of_a_killed_run_with_a_file_copied_in_never_counts(self, par, monkeypatch) -> None:
        """The copy keeps the size and the time of the file."""
        with monkeypatch.context() as m:
            m.setattr(substep_resume, "record_end", lambda *args: None)
            par.run("K2", "place", "route")
        file = par.rundir / "pre_route" / "placement"
        times = (file.stat().st_atime, file.stat().st_mtime)
        while file.stat().st_ctime <= (par.rundir / "latest").lstat().st_ctime:
            file.write_text("placement of K9")
            os.utime(file, times)
        assert par.next_start() == "place"

    def test_a_repeated_run_that_fails_goes_on_from_the_folder_it_wrote_again(self, par) -> None:
        (par.rundir / "par-output.json").write_text("{}")
        par.stamp(par.rundir / "par-output.json")
        assert par.next_start() is None
        par.run("K1", "place")
        assert par.next_start() == "place"

    def test_a_folder_that_somebody_wrote_again_in_place_does_not_count(self, par) -> None:
        par.write("route")
        par.link("pre_route")
        assert par.next_start() == "place"

    def test_a_folder_that_another_tool_began_to_write_again_does_not_count(self, par) -> None:
        """The clock was set back, so its newest file is one that the tool did not get to."""
        (par.rundir / "pre_route" / "netlist").write_text("netlist of K2")
        os.utime(par.rundir / "pre_route" / "netlist", (1000001, 1000001))
        assert par.next_start() == "place"

    def test_a_folder_whose_files_are_being_replaced_does_not_count(self, par, monkeypatch) -> None:
        def replaced(path, *args, **kwargs):
            if str(path).endswith(os.path.join("pre_route", "netlist")):
                raise FileNotFoundError(path)
            return lstat(path, *args, **kwargs)

        lstat = os.lstat
        monkeypatch.setattr(os, "lstat", replaced)
        assert substep_resume.confirmed_checkpoints(str(par.rundir), "innovus.log") == ["place"]
        assert par.next_start() == "place"

    def test_a_run_that_was_told_to_stop_goes_on_from_its_last_step(self, par) -> None:
        """Then the script also saves post_route, and the latest link points at that."""
        par.run("K2", "place", "route", then=lambda: par.link("post_route"))
        assert par.next_start() == "route"

    def test_a_start_from_the_step_where_the_last_run_was_told_to_stop_counts(self, par) -> None:
        par.run("K2", "place", "route", then=lambda: par.link("post_route"))
        par.run("K2", "finish", start="route")
        assert par.next_start() == "finish"

    @pytest.mark.parametrize("latest", ["pre_place", "post_place"])
    @pytest.mark.parametrize("written", [(), ("netlist",)], ids=["not at all", "in part"])
    def test_a_write_that_was_interrupted_never_counts(self, par, written, latest) -> None:
        """The latest link is still that of the run before."""
        par.run("K2", "place", then=lambda: par.link(latest))
        par.run("K1", half="place", written=written)
        assert par.next_start() is None
        par.run("K2", half="place", written=written)
        assert par.next_start() is None

    def test_a_write_that_was_interrupted_never_counts_with_a_clock_set_back(self, par) -> None:
        """The log of the first run names route as well, and is newer than the folder."""
        par.run("K1", "place", "route", "finish")
        par.now -= 100000
        par.run("K2", "place", half="route", written=("netlist",))
        assert par.next_start() == "place"

    def test_a_run_that_ends_with_an_exception_has_ended(self, par) -> None:
        def stopped() -> None:
            raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            par.run("K2", "place", then=stopped)
        for name in ("netlist", "placement"):
            (par.rundir / "pre_place" / name).write_text("of another program")
            os.utime(par.rundir / "pre_place" / name, (par.now, par.now))
        par.stamp(par.log)
        assert par.next_start() is None
