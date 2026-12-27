import argparse
import itertools
import os
import threading

import pytest

from hammer.shell import pd_store_cli
from hammer.vlsi import pd_cache, pd_store, substep_resume
from tests.utils import fake_checkpoint_db as team
from tests.utils.step_databases import SynFlow, full


class Syn:
    """Failed attempts of a stage in one run folder, and the database of the team. key names the present inputs."""

    def __init__(self, rundir, monkeypatch) -> None:
        self.rundir = rundir
        self.now = 1000000
        self.db = team.resume_env(monkeypatch)
        self.driver = team.driver([])
        monkeypatch.setenv("HAMMER_PD_CACHE", "0")
        monkeypatch.setattr(pd_cache, "_stage_module", lambda driver, tag: "top")
        monkeypatch.setattr(substep_resume, "_stage_key", lambda driver, tag: self.key)

    def attempt(self, key, *steps, killed=False, then=lambda: None, **start) -> None:
        """An attempt with the inputs key that saves the steps. When it is killed, only its tool gets to the end."""
        self.key = key
        substep_resume.record_attempt(self.driver, "synthesis", str(self.rundir), None, **start)
        log = self.rundir / f"genus.log{len(list(self.rundir.glob('genus.log*'))) or ''}"
        log.write_text(f"started at {self.now}\n")

        def tool() -> tuple:
            for step in steps:
                (self.rundir / f"pre_{step}").write_text(f"{step} of {key}")
                self.stamp(self.rundir / f"pre_{step}")
                with open(log, "a") as f:
                    f.write(f"Finished exporting design database to file 'pre_{step}'\n")
                self.stamp(log)
            then()
            return False, {}

        if killed:
            tool()
        else:
            pd_cache.cache_or_run(self.driver, "synthesis", str(self.rundir), "syn-output.json", tool)

    def stamp(self, path) -> None:
        self.now += 10
        os.utime(path, (self.now, self.now))

    def push(self) -> None:
        substep_resume.push_checkpoint_db(self.driver, "synthesis", str(self.rundir), "genus.log")

    def next_start(self):
        """The step whose database the next run starts from."""
        plan = substep_resume.plan_resume(self.driver, "synthesis", str(self.rundir), "syn-output.json", "genus.log")
        return plan and plan["step"]

    def rows(self) -> list:
        return sorted(self.db.rows)


@pytest.fixture
def syn(tmp_path, monkeypatch) -> Syn:
    syn = Syn(tmp_path, monkeypatch)
    syn.attempt("K1", "a", "b", "c")
    return syn


def test_a_run_uploads_its_own_newest_checkpoint(syn) -> None:
    syn.attempt("K2", "a", "b", then=syn.push)
    assert syn.rows() == [("K2", "b")]
    assert syn.db.rows[("K2", "b")]["saved_seconds"] == 20
    syn.db.rows.clear()
    syn.push()
    assert syn.rows() == [("K2", "b")]


def test_a_run_uploads_nothing_before_its_first_checkpoint(syn) -> None:
    syn.attempt("K2", then=syn.push)
    syn.push()
    assert syn.rows() == []


def test_a_run_from_a_database_of_other_inputs_uploads_nothing(syn) -> None:
    syn.attempt("K2", "c", then=syn.push, start_step="b")
    syn.push()
    assert syn.rows() == []


def test_a_running_tool_stamps_only_its_own_checkpoints(syn, monkeypatch) -> None:
    monkeypatch.setenv("HAMMER_CHECKPOINT_STREAM_SECS", "0.01")
    monkeypatch.setattr(pd_cache, "_live_tool_cpu_seconds", lambda: 1.0)
    pushed = threading.Event()
    monkeypatch.setattr(substep_resume, "push_checkpoint_db", lambda *args, **kw: pushed.set() or "a")
    syn.attempt("K2", "a", then=lambda: pushed.wait(20))
    assert pushed.is_set()
    assert [path.name for path in syn.rundir.glob("*.cpustamp")] == ["pre_a.cpustamp"]


def test_a_running_tool_renews_the_stamp_of_a_checkpoint_that_it_writes_again(syn, monkeypatch) -> None:
    """Once, as the stamp is the CPU time that the tool had used when it wrote the checkpoint."""
    stamp = syn.rundir / "pre_a.cpustamp"
    stamp.write_text("0.000\n")
    syn.stamp(stamp)
    seconds, seen, enough = itertools.count(1), [], threading.Event()

    def push(*args, **kw) -> None:
        seen.append(stamp.read_text())
        if len(seen) == 3:
            enough.set()

    monkeypatch.setenv("HAMMER_CHECKPOINT_STREAM_SECS", "0.01")
    monkeypatch.setattr(pd_cache, "_live_tool_cpu_seconds", lambda: next(seconds))
    monkeypatch.setattr(substep_resume, "push_checkpoint_db", push)
    syn.attempt("K2", "a", then=lambda: enough.wait(20))
    assert enough.is_set() and len(set(seen)) == 1 and seen[0] != "0.000\n"


def _push_by_hand(syn, step=None, key=None) -> int:
    return pd_store_cli._cmd_checkpoints_push(argparse.Namespace(
        rundir=str(syn.rundir), stage="syn", step=step, key=key, design=None, module=None, project=None))


def test_studio_uploads_only_checkpoints_of_the_present_inputs(syn, capsys) -> None:
    syn.attempt("K2", "a")
    assert _push_by_hand(syn, step="c") == 1
    assert "Confirmed: a." in capsys.readouterr().out
    assert _push_by_hand(syn) == 0
    assert syn.rows() == [("K2", "a")]


def test_studio_uploads_with_a_given_key_from_a_folder_without_a_marker(syn) -> None:
    substep_resume.clean_checkpoints(str(syn.rundir))
    assert _push_by_hand(syn) == 1
    assert _push_by_hand(syn, key="K1") == 0
    assert syn.rows() == [("K1", "c")]


def test_studio_uploads_no_checkpoint_that_somebody_put_there_while_the_tool_ran(syn, capsys) -> None:
    """The log of the run before names that step, the log of this run does not."""
    def put_there() -> None:
        (syn.rundir / "pre_c").write_text("c of another folder")
        os.utime(syn.rundir / "pre_c", (1000001, 1000001))
        while (syn.rundir / "genus.log1").stat().st_ctime <= (syn.rundir / "pre_c").stat().st_ctime:
            syn.stamp(syn.rundir / "genus.log1")

    syn.attempt("K2", "a", then=put_there)
    assert _push_by_hand(syn, step="c") == 1
    assert "Confirmed: a." in capsys.readouterr().out


def _fetch_by_id(syn, key, step, dest) -> None:
    [ckpt_id] = [row["id"] for row in syn.db.rows.values() if (row["stage_key"], row["step"]) == (key, step)]
    assert pd_store_cli._cmd_checkpoints_fetch(argparse.Namespace(id=ckpt_id, dest=str(dest))) == 0


class TestFetched:
    @pytest.fixture
    def pushed(self, syn) -> Syn:
        """The databases b and c of K1 in the database of the team, and a run with K2 in the folder that was killed."""
        syn.push()
        assert _push_by_hand(syn, step="b") == 0
        syn.attempt("K2", "a", "b", killed=True)
        return syn

    def test_a_database_fetched_by_its_number_never_counts(self, pushed, monkeypatch) -> None:
        """Also not when it keeps the time that it had where it was made, as a database folder does."""
        materialize = pd_store.materialize_checkpoint
        before = (pushed.rundir / "pre_b").stat().st_mtime - 5

        def with_its_old_time(rec, rundir):
            dest = materialize(rec, rundir)
            os.utime(dest, (before, before))
            pushed.stamp(rundir / "genus.log1")
            return dest

        monkeypatch.setattr(pd_store, "materialize_checkpoint", with_its_old_time)
        _fetch_by_id(pushed, "K1", "b", pushed.rundir)
        assert (pushed.rundir / "pre_b").read_text() == "b of K1"
        assert pushed.next_start() == "a"

    def test_a_fetched_database_leaves_the_others_as_they_are(self, pushed) -> None:
        """Here somebody put back pre_b of K1 while the tool ran."""
        (pushed.rundir / "pre_b").write_text("b of K1")
        os.utime(pushed.rundir / "pre_b", (1000030, 1000030))
        while (pushed.rundir / "genus.log1").stat().st_ctime <= (pushed.rundir / "pre_b").stat().st_ctime:
            pushed.stamp(pushed.rundir / "genus.log1")
        assert substep_resume.own_checkpoints(str(pushed.rundir)) == ["a"]
        _fetch_by_id(pushed, "K1", "c", pushed.rundir)
        assert substep_resume.own_checkpoints(str(pushed.rundir)) == ["a"]

    def test_a_folder_without_runs_gets_only_the_database(self, pushed, tmp_path) -> None:
        _fetch_by_id(pushed, "K1", "b", tmp_path / "elsewhere")
        assert os.listdir(tmp_path / "elsewhere") == ["pre_b"]

    def test_a_start_from_a_fetched_database_of_the_present_inputs_counts(self, pushed, tmp_path) -> None:
        pushed.rundir, pushed.key = tmp_path / "elsewhere", "K1"
        for step in ("b", "c"):
            assert substep_resume.ensure_step_checkpoint(
                pushed.driver, "synthesis", str(pushed.rundir), step) == (True, "database")
        pushed.attempt("K1", start_step="b")
        pushed.attempt("K1", "c", start_step="b")
        pushed.db.rows.clear()
        assert pushed.next_start() == "c"

    @pytest.mark.parametrize("inclusive", [True, False], ids=["from", "after"])
    def test_what_a_start_from_the_fetched_last_resume_point_wrote_is_not_uploaded(self, syn, tmp_path,
                                                                                    inclusive) -> None:
        """Genus must run write_regs again in every run, so nobody can go on from a later step."""
        syn.attempt("K2", "write_regs", then=syn.push)
        syn.rundir = tmp_path / "elsewhere"
        assert substep_resume.ensure_step_checkpoint(
            syn.driver, "synthesis", str(syn.rundir), "write_regs") == (True, "database")
        syn.attempt("K2", "write_outputs", then=syn.push, start_step="write_regs", start_inclusive=inclusive)
        syn.push()
        assert _push_by_hand(syn) == 1
        assert syn.rows() == [("K2", "write_regs")]
        assert syn.next_start() == "write_regs"

    @pytest.mark.parametrize("folder", ["", "elsewhere"], ids=["run folder", "new folder"])
    def test_a_start_from_a_fetched_database_of_other_inputs_never_counts(self, pushed, folder) -> None:
        pushed.rundir = pushed.rundir / folder
        _fetch_by_id(pushed, "K1", "b", pushed.rundir)
        pushed.attempt("K2", "c", start_step="b")
        assert pushed.next_start() is None


def test_a_start_from_a_partners_database_folder_counts(tmp_path, monkeypatch) -> None:
    db = team.resume_env(monkeypatch)
    library, driver = team.library(tmp_path), team.driver([])
    rundir_a, rundir_b = team.clone(tmp_path / "s1"), team.clone(tmp_path / "s2")
    team.push(monkeypatch, db, "s1", rundir_a, library)
    team.as_partner(monkeypatch, db, "s2", rundir_b)
    assert substep_resume.ensure_step_checkpoint(
        driver, "par", str(rundir_b), "place_opt_design", "innovus.log") == (True, "database")
    substep_resume.record_attempt(driver, "par", str(rundir_b), None, start_step="place_opt_design",
                                  log_name="innovus.log")
    team.innovus_writes(rundir_b, "clock_tree", library, 3000)
    plan = substep_resume.plan_resume(driver, "par", str(rundir_b), "par-output.json", "innovus.log")
    assert plan is not None and plan["step"] == "clock_tree"


def test_success_clears_the_uploads_of_all_inputs_that_the_folder_tried(syn) -> None:
    syn.push()
    syn.attempt("K2", "a", then=syn.push)
    syn.attempt("K3", "c", start_step="a")
    [row] = [dict(row) for row in syn.db.rows.values() if row["stage_key"] == "K2"]
    for key in ("K3", "of a partner"):
        syn.db.rows[(key, "a")] = dict(row, stage_key=key)
    assert substep_resume.clear_checkpoint_db(syn.driver, "synthesis", str(syn.rundir)) == 3
    assert syn.rows() == [("of a partner", "a")]


def test_success_clears_them_also_after_a_resumed_run_that_failed(tmp_path, monkeypatch) -> None:
    flow = SynFlow(tmp_path, monkeypatch)
    db = team.FakeCheckpointDB().install(monkeypatch)
    monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "1")
    flow.dies_in = "step3"
    for knob in (1, 2, 2):
        assert flow.syn(knob=knob) == 1
    assert [steps[0] for steps in flow.runs] == ["step1", "step1", "step3"]
    assert len(db.rows) == 2
    flow.dies_in = ""
    assert flow.syn(knob=2) == 0
    assert flow.result() == full(2)
    assert db.rows == {}
