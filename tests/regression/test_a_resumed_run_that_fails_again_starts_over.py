import json
import os
import signal
import threading

import pytest

from hammer.vlsi import pd_cache, pd_store, substep_resume
from hammer.vlsi.substep_resume import MARKER_NAME, plan_resume, record_attempt
from tests.utils.step_databases import SynFlow, full

STARTS_OVER = "so this run starts from the first step"


@pytest.fixture
def flow(tmp_path, monkeypatch) -> SynFlow:
    return SynFlow(tmp_path, monkeypatch)


def test_a_step_that_needs_an_earlier_steps_variable_passes_after_two_more_calls(flow, capsys) -> None:
    flow.can_run = lambda name: name != "step3" or "step1" in flow.runs[-1]
    flow.dies_in = "step3"
    assert flow.syn() == 1
    flow.dies_in = ""
    assert flow.syn() == 1
    assert flow.runs[-1] == ["step3"]
    assert STARTS_OVER not in capsys.readouterr().out
    assert flow.syn() == 0
    assert flow.runs[-1] == ["step1", "step2", "step3", "step4"]
    assert flow.result() == full()
    said = capsys.readouterr().out
    assert said.count("the last run went on from step 'step3'") == said.count(STARTS_OVER) == 1


def test_a_resumed_run_that_got_further_is_resumed_again(flow, capsys) -> None:
    flow.dies_in = "step2"
    assert flow.syn() == 1
    flow.dies_in = "step4"
    assert flow.syn() == 1
    flow.dies_in = ""
    assert flow.syn() == 0
    assert flow.runs == [["step1", "step2"], ["step2", "step3", "step4"], ["step4"]]
    assert flow.result() == full()
    assert STARTS_OVER not in capsys.readouterr().out


def test_a_full_run_that_fails_is_resumed_again(flow) -> None:
    flow.dies_in = "step3"
    for _ in range(4):
        assert flow.syn() == 1
    assert [steps[0] for steps in flow.runs] == ["step1", "step3", "step1", "step3"]


def test_a_failed_resume_starts_over_also_when_its_database_is_gone(flow) -> None:
    flow.dies_in = "step4"
    assert flow.syn() == 1
    assert flow.syn() == 1
    (flow.rundir / "pre_step4").unlink()
    assert flow.syn() == 1
    assert [steps[0] for steps in flow.runs] == ["step1", "step4", "step1"]


def test_an_interrupted_resume_is_repeated_once(flow, monkeypatch, capsys) -> None:
    flow.dies_in = "step4"
    assert flow.syn() == 1
    flow.interrupted_in = "step4"
    for _ in range(2):
        with pytest.raises(KeyboardInterrupt):
            flow.syn()
    assert STARTS_OVER not in capsys.readouterr().out
    flow.dies_in = flow.interrupted_in = ""
    assert flow.syn() == 0
    assert [steps[0] for steps in flow.runs] == ["step1", "step4", "step4", "step1"]
    assert flow.result() == full()
    assert capsys.readouterr().out.count(STARTS_OVER) == 1


def test_an_interrupted_resume_goes_on_when_nothing_is_wrong(flow) -> None:
    flow.dies_in = "step4"
    assert flow.syn() == 1
    flow.interrupted_in = "step4"
    with pytest.raises(KeyboardInterrupt):
        flow.syn()
    flow.dies_in = flow.interrupted_in = ""
    assert flow.syn() == 0
    assert [steps[0] for steps in flow.runs] == ["step1", "step4", "step4"]
    assert flow.result() == full()


class FakeDb:
    """The checkpoint table: (key, step) rows, newest last."""

    def __init__(self, monkeypatch, *rows) -> None:
        self.rows = list(rows)
        monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "1")
        monkeypatch.setattr(pd_store, "fetch_checkpoint", self.fetch)
        monkeypatch.setattr(pd_store, "delete_checkpoints", self.delete)
        monkeypatch.setattr(pd_store, "materialize_checkpoint",
                            lambda rec, rundir: (rundir / f"pre_{rec['step']}").write_text("fetched"))

    def fetch(self, stage_key=None, step=None, ckpt_id=None):
        hits = [r for r in self.rows if r[0] == stage_key and step in (None, r[1])]
        return {"step": hits[-1][1], "size_bytes": 1} if hits else None

    def delete(self, stage_key=None, step=None, **kw):
        self.rows = [r for r in self.rows if r != (stage_key, step)]


class Runs:
    """Attempts of a stage. Each plans and records itself, then its tool saves databases, names them in a log of its
    own, and fails. sigterms counts the signals that the process handled itself."""

    def __init__(self, rundir, monkeypatch) -> None:
        self.rundir = rundir
        self.sigterms = 0
        self.now = 1000
        self.key = "K"
        monkeypatch.setattr(substep_resume, "_stage_key", lambda driver, tag: self.key)
        monkeypatch.delenv("HAMMER_SUBSTEP_RESUME", raising=False)
        monkeypatch.setenv("HAMMER_PD_CACHE", "0")
        monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "0")

    def _stamp(self, name) -> None:
        self.now += 10
        os.utime(self.rundir / name, (self.now, self.now))

    def attempt(self, *saved, end="failed"):
        """Returns the step it went on from. One that is killed gets no chance to note how it ended."""
        plan = plan_resume(None, "synthesis", str(self.rundir), "syn-output.json", "genus.log")
        step = plan["step"] if plan else None
        record_attempt(None, "synthesis", str(self.rundir), step)
        self._stamp(MARKER_NAME)

        def tool() -> tuple:
            for name in saved:
                (self.rundir / f"pre_{name}").write_text(f"{name} at {self.now}")
                self._stamp(f"pre_{name}")
            log = f"genus.log{len(list(self.rundir.glob('genus.log*'))) or ''}"
            (self.rundir / log).write_text("started\n" + "".join(
                f"Finished exporting design database to file 'pre_{name}'\n" for name in saved))
            self._stamp(log)
            if end == "interrupted":
                raise KeyboardInterrupt
            if end == "cancelled":
                os.kill(os.getpid(), signal.SIGTERM)
            return False, {}

        if end == "killed":
            tool()
            return step
        try:
            pd_cache.cache_or_run(None, "synthesis", str(self.rundir), "syn-output.json", tool)
        except KeyboardInterrupt:
            assert end == "interrupted"
        return step


@pytest.fixture
def runs(tmp_path, monkeypatch):
    """Runs in a process that handles SIGTERM itself and lives on, as an Airflow task does."""
    def on_term(signum, frame) -> None:
        runs.sigterms += 1

    runs = Runs(tmp_path, monkeypatch)
    before = signal.signal(signal.SIGTERM, on_term)
    yield runs
    assert signal.signal(signal.SIGTERM, before) is on_term


def test_the_run_after_a_failed_resume_never_steps_back_to_an_older_checkpoint(runs) -> None:
    assert runs.attempt("a", "b", "c") is None
    assert runs.attempt() == "c"
    assert runs.attempt() is None
    assert runs.attempt() is None


@pytest.mark.parametrize("cut_off", ["killed", "interrupted", "cancelled"])
def test_a_resume_that_was_cut_off_is_repeated_once(runs, cut_off) -> None:
    assert runs.attempt("a", "b", end=cut_off) is None
    assert runs.attempt(end=cut_off) == "b"
    assert runs.attempt("c", end=cut_off) == "b"
    assert runs.attempt(end=cut_off) == "c"
    assert runs.attempt(end=cut_off) == "c"
    assert runs.attempt("a", end=cut_off) is None
    assert runs.attempt() == "a"
    assert runs.sigterms == (6 if cut_off == "cancelled" else 0)


@pytest.mark.parametrize("cut_off", ["killed", "interrupted", "cancelled"])
def test_a_resume_that_fails_after_one_that_was_cut_off_starts_over(runs, cut_off) -> None:
    assert runs.attempt("a", "b") is None
    assert runs.attempt(end=cut_off) == "b"
    assert runs.attempt() == "b"
    assert runs.attempt() is None


def test_a_process_that_a_sigterm_ends_is_left_alone(flow) -> None:
    before = signal.signal(signal.SIGTERM, signal.SIG_DFL)
    flow.can_run = lambda name: signal.getsignal(signal.SIGTERM) == signal.SIG_DFL
    try:
        assert flow.syn() == 0
    finally:
        signal.signal(signal.SIGTERM, before)


def test_a_stage_that_runs_in_a_thread_can_be_resumed(runs) -> None:
    """Only the main thread may handle signals."""
    thread = threading.Thread(target=runs.attempt, args=("a",))
    thread.start()
    thread.join()
    assert runs.attempt() == "a"


@pytest.mark.parametrize("cut_off", ["killed", "interrupted", "cancelled"])
def test_a_fetched_checkpoint_is_fetched_once_more_after_a_run_that_was_cut_off(runs, monkeypatch, cut_off) -> None:
    FakeDb(monkeypatch, ("K", "b"))
    assert [runs.attempt(end=cut_off) for _ in range(3)] == ["b", "b", None]


def test_changed_inputs_get_two_tries_of_their_own(runs, monkeypatch) -> None:
    FakeDb(monkeypatch, ("K", "b"), ("K2", "b"))
    assert runs.attempt(end="killed") == "b"
    runs.key = "K2"
    assert [runs.attempt(end="killed") for _ in range(3)] == ["b", "b", None]


def test_steps_past_the_last_resume_point_are_no_later_checkpoint(runs) -> None:
    """Genus must run write_regs again in every run, so a database of a step after it is no place to go on from."""
    assert runs.attempt("syn_map", "write_regs", "write_outputs") is None
    assert runs.attempt("write_outputs") == "write_regs"
    assert runs.attempt("syn_map") is None
    assert runs.attempt() == "syn_map"


def test_a_run_never_starts_past_the_last_resume_point_when_the_logs_are_gone(runs) -> None:
    assert runs.attempt("syn_map", "write_regs", "write_outputs") is None
    for log in runs.rundir.glob("genus.log*"):
        log.unlink()
    assert runs.attempt() == "write_regs"


def test_a_run_never_starts_at_a_step_that_was_moved_past_the_last_resume_point(runs) -> None:
    runs.key = "K before"
    assert runs.attempt("syn_map", "extra", "write_regs") is None
    runs.key = "K"
    assert runs.attempt("syn_map", "write_regs", "extra") is None
    assert runs.attempt() == "write_regs"


@pytest.mark.parametrize("cut_off", ["killed", "interrupted", "cancelled"])
def test_a_run_from_the_fetched_last_resume_point_is_repeated_from_there(runs, monkeypatch, cut_off) -> None:
    FakeDb(monkeypatch, ("K", "write_regs"))
    assert [runs.attempt("write_outputs", end=cut_off) for _ in range(3)] == ["write_regs", "write_regs", None]


def test_the_failed_checkpoints_are_dropped_from_the_database(runs, monkeypatch) -> None:
    assert runs.attempt("a", "b") is None
    db = FakeDb(monkeypatch, ("K", "of a partner"), ("K", "a"), ("K", "b"), ("other", "b"))
    assert runs.attempt() == "b"
    assert runs.attempt() is None
    assert db.rows == [("K", "of a partner"), ("other", "b")]


def test_the_failed_checkpoint_is_dropped_from_the_database_when_it_is_gone_here(runs, monkeypatch) -> None:
    assert runs.attempt("write_regs", "write_outputs") is None
    db = FakeDb(monkeypatch, ("K", "write_regs"))
    assert runs.attempt() == "write_regs"
    (runs.rundir / "pre_write_regs").unlink()
    assert runs.attempt() is None
    assert db.rows == []


@pytest.mark.parametrize("saved", [(), ("write_regs", "write_outputs")])
def test_a_first_run_without_a_checkpoint_to_go_on_from_still_fetches_one(runs, monkeypatch, saved) -> None:
    FakeDb(monkeypatch)
    assert runs.attempt(*saved) is None
    (runs.rundir / "pre_write_regs").unlink(missing_ok=True)
    FakeDb(monkeypatch, ("K", "syn_map"))
    assert runs.attempt() == "syn_map"


def test_changed_inputs_fetch_their_own_checkpoint_after_a_failed_resume(runs, monkeypatch) -> None:
    FakeDb(monkeypatch, ("K", "b"), ("K2", "c"), ("K3", "d"))
    assert runs.attempt() == "b"
    runs.key = "K2"
    assert runs.attempt() == "c"
    runs.key = "of nobody"
    assert runs.attempt() is None
    runs.key = "K3"
    assert runs.attempt() == "d"


def test_a_fetched_checkpoint_that_fails_is_not_fetched_for_the_next_run(runs, monkeypatch) -> None:
    said = []
    FakeDb(monkeypatch, ("K", "b"))
    monkeypatch.setattr(substep_resume, "_log_info", lambda driver, text: said.append(text))
    assert runs.attempt() == "b"
    del said[:]
    assert runs.attempt() is None
    assert len(said) == 1 and "from step 'b'" in said[0] and STARTS_OVER in said[0]


def test_a_marker_that_lists_burned_steps_and_no_end_still_resumes(runs) -> None:
    runs.attempt("a", "b")
    (runs.rundir / MARKER_NAME).write_text(json.dumps({"stage_key": "K", "resumed_from": "c", "burned": ["b", "c"]}))
    assert runs.attempt() == "b"


@pytest.mark.parametrize("text", ["[]", "{", None])
def test_the_end_of_a_run_never_fails_over_the_marker(tmp_path, text) -> None:
    if text is not None:
        (tmp_path / MARKER_NAME).write_text(text)
    substep_resume.record_end(str(tmp_path), "genus.log")
    assert (tmp_path / MARKER_NAME).exists() == (text is not None)


def test_the_end_of_a_run_never_fails_over_a_full_disk(runs, monkeypatch) -> None:
    def refused(*args) -> None:
        raise OSError("no space left on device")

    runs.attempt("a", end="killed")
    monkeypatch.setattr(substep_resume, "write_marker", refused)
    substep_resume.record_end(str(runs.rundir), "genus.log")
