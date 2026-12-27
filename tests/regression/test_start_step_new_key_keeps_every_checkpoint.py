import json
import os
import time
from pathlib import Path

import pytest

from hammer.config import HammerJSONEncoder
from hammer.vlsi import CLIDriver, HammerTool, rtl_check, substep_resume
from hammer.vlsi.substep_resume import MARKER_NAME, own_checkpoints, record_attempt


def _attempt(rundir, steps, t):
    for i, step in enumerate(steps):
        (rundir / f"pre_{step}").write_text(f"db {step} {t}")
        os.utime(rundir / f"pre_{step}", (t + i, t + i))
    (rundir / "genus.log").write_text("".join(
        f"Finished exporting design database to file 'pre_{s}'\n" for s in steps))
    os.utime(rundir / "genus.log", (t + len(steps), t + len(steps)))


def _present(rundir):
    return sorted(p.name[len("pre_"):] for p in rundir.glob("pre_*"))


@pytest.fixture
def rundir(tmp_path, monkeypatch):
    monkeypatch.setattr(substep_resume, "_stage_key", lambda driver, tag: "K2")
    (tmp_path / MARKER_NAME).write_text(json.dumps({"stage_key": "K1"}))
    _attempt(tmp_path, ["a", "b", "c", "d", "e"], 1000)
    return tmp_path


def _record(rundir, resumed_from=None, **kw):
    """Record an attempt and return the key under which its checkpoints count. The earlier ones stay, uncounted."""
    before = _present(rundir)
    record_attempt(None, "synthesis", str(rundir), resumed_from, log_name="genus.log", **kw)
    assert _present(rundir) == before
    assert own_checkpoints(str(rundir)) == []
    return json.loads((rundir / MARKER_NAME).read_text())["stage_key"]


class TestRecordAttemptUnderANewKey:
    """An attempt that reads a checkpoint of other inputs counts under no key."""

    def test_from_step_reads_that_step(self, rundir) -> None:
        assert _record(rundir, start_step="c") is None

    def test_after_step_reads_the_next_step(self, rundir) -> None:
        (rundir / "pre_b").unlink()
        assert _record(rundir, start_step="b", start_inclusive=False) is None

    def test_after_the_unannounced_first_step_reads_the_next_static_step(self, rundir) -> None:
        (rundir / "genus.log").unlink()
        assert _record(rundir, start_step="init", start_inclusive=False,
                       step_names=["init", "a", "b", "c", "d", "e"]) is None

    def test_after_step_takes_the_next_step_from_the_hooks_too(self, rundir) -> None:
        def c(tool: HammerTool) -> bool:
            return True
        (rundir / "pre_d").unlink()
        assert _record(rundir, start_step="b", start_inclusive=False, step_names=["a", "b", "d", "e"],
                       hooks=[HammerTool.make_post_insertion_hook("b", c)]) is None

    def test_unannounced_from_step_reads_that_step(self, rundir) -> None:
        (rundir / "pre_x").write_text("fetched by id")
        assert _record(rundir, start_step="x") is None

    def test_a_start_step_without_a_checkpoint_reads_none(self, rundir) -> None:
        assert _record(rundir, start_step="x") == "K2"
        assert _record(rundir, start_step="e", start_inclusive=False) == "K2"

    def test_automatic_resume_reads_only_checkpoints_of_the_new_key(self, rundir) -> None:
        assert _record(rundir, resumed_from="c") == "K2"

    def test_run_from_the_first_step_reads_none(self, rundir) -> None:
        assert _record(rundir) == "K2"

    @pytest.mark.parametrize("inclusive, counted", [(True, ["a", "b", "c"]), (False, ["a", "b", "c", "d"])],
                             ids=["from", "after"])
    def test_unchanged_key_counts_what_precedes_the_run(self, rundir, monkeypatch, inclusive, counted) -> None:
        monkeypatch.setattr(substep_resume, "_stage_key", lambda driver, tag: "K1")
        record_attempt(None, "synthesis", str(rundir), None, start_step="c", start_inclusive=inclusive)
        assert _present(rundir) == ["a", "b", "c", "d", "e"]
        assert own_checkpoints(str(rundir)) == counted


@pytest.mark.parametrize("ts, resumed_from, counted", [(1000.4, None, "abcde"), (1002, "c", "abcde"), (1002, None, "")],
                         ids=["from the first step", "resumed", "from a step that the user chose"])
def test_a_marker_without_a_list_of_databases_does_not_vouch_for_a_chosen_start(rundir, ts, resumed_from,
                                                                                counted) -> None:
    (rundir / MARKER_NAME).write_text(json.dumps({"stage_key": "K1", "ts": ts, "resumed_from": resumed_from}))
    assert own_checkpoints(str(rundir)) == list(counted)


def _fixed_digest(paths, include_dirs=(), defines=(), top_module=None):
    return "0" * 64, []


@pytest.fixture
def cli(monkeypatch):
    monkeypatch.setattr(rtl_check, "digest_units", _fixed_digest)
    monkeypatch.setattr(rtl_check, "digest_files", _fixed_digest)
    monkeypatch.delenv("HAMMER_PD_CACHE", raising=False)
    monkeypatch.delenv("HAMMER_AIRFLOW_DESIGN", raising=False)
    monkeypatch.delenv("HAMMER_SUBSTEP_RESUME", raising=False)
    monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "0")


def _config(tmp_path: Path, **extra) -> None:
    rtl = tmp_path / "top.v"
    rtl.write_text("module dummy(input a, output b); assign b = a; endmodule\n")
    (tmp_path / "mock").mkdir(exist_ok=True)
    cfg = {
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.synthesis_tool": "hammer.synthesis.mocksynth",
        "vlsi.core.par_tool": "hammer.par.nop",
        "vlsi.inputs.hierarchical.config_source": "none",
        "vlsi.technology.extra_macro_sizes": [],
        "synthesis.inputs.top_module": "dummy",
        "synthesis.inputs.input_files": [str(rtl)],
        "synthesis.mocksynth.temp_folder": str(tmp_path / "mock"),
    }
    cfg.update(extra)
    (tmp_path / "config.json").write_text(json.dumps(cfg, cls=HammerJSONEncoder, indent=4))


def _run(tmp_path: Path, action: str, *flags: str) -> int:
    with pytest.raises(SystemExit) as cm:
        CLIDriver().main(args=[action, *flags, "-o", str(tmp_path / "output.json"),
                               "-p", str(tmp_path / "config.json"),
                               "--obj_dir", str(tmp_path / "obj"), "--log", str(tmp_path / "log.txt")])
    return cm.value.code


class TestSynStartStep:
    def _synced(self, tmp_path):
        _config(tmp_path)
        assert _run(tmp_path, "syn") == 0
        rundir = tmp_path / "obj" / "syn-rundir"
        _attempt(rundir, ["step2", "step3", "step4"], time.time() - 1000)
        return rundir

    def test_from_step_after_a_config_change_keeps_every_checkpoint(self, tmp_path, cli) -> None:
        rundir = self._synced(tmp_path)
        _config(tmp_path, **{"synthesis.mocksynth.step4": "changed"})
        assert _run(tmp_path, "syn", "--from_step", "step3") == 0
        assert _present(rundir) == ["step2", "step3", "step4"]

    def test_after_step_after_a_config_change_keeps_every_checkpoint(self, tmp_path, cli) -> None:
        rundir = self._synced(tmp_path)
        _config(tmp_path, **{"synthesis.mocksynth.step4": "changed"})
        assert _run(tmp_path, "syn", "--after_step", "step2") == 0
        assert _present(rundir) == ["step2", "step3", "step4"]

    def test_after_the_first_step_after_a_config_change_keeps_every_checkpoint(self, tmp_path, cli) -> None:
        rundir = self._synced(tmp_path)
        _config(tmp_path, **{"synthesis.mocksynth.step4": "changed"})
        assert _run(tmp_path, "syn", "--after_step", "step1") == 0
        assert _present(rundir) == ["step2", "step3", "step4"]

    def test_from_step_with_unchanged_inputs_keeps_every_checkpoint(self, tmp_path, cli) -> None:
        rundir = self._synced(tmp_path)
        assert _run(tmp_path, "syn", "--from_step", "step3") == 0
        assert _present(rundir) == ["step2", "step3", "step4"]
