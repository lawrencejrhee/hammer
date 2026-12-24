import json
from pathlib import Path

import pytest

from hammer.par.nop import NopPlaceAndRoute
from hammer.synthesis.nop import NopSynth
from hammer.vlsi import CLIDriver, HammerTool, pd_store, rtl_check, substep_resume
from tests.utils.fake_checkpoint_db import FakeCheckpointDB

LOGS = {"syn": ("genus.log", "Finished exporting design database to file 'pre_place'\n"),
        "par": ("innovus.log", "Writing Binary DB to pre_place/ in single-threaded mode...\n")}


class Build:
    """A block in a top, or a flat design, on tools with one step that writes a checkpoint before it."""

    def __init__(self, tmp_path: Path, monkeypatch, suffix: str) -> None:
        self.tmp, self.obj, self.suffix, self.fails = tmp_path, tmp_path / "obj", suffix, False
        self.db = FakeCheckpointDB().install(monkeypatch)
        hierarchy = {"config_source": "manual", "top_module": "top", "mode": "hierarchical", "constraints": [],
                     "manual_modules": [{"top": ["leaf"]}], "manual_placement_constraints": []}
        for block in ("leaf", "top"):
            (tmp_path / f"{block}.v").write_text(f"module {block}; endmodule\n")
        self.config = {
            "vlsi.core.technology": "hammer.technology.nop",
            "vlsi.core.build_system": "sledgehammer",
            "vlsi.core.synthesis_tool": "hammer.synthesis.nop",
            "vlsi.core.par_tool": "hammer.par.nop",
            "vlsi.technology.extra_macro_sizes": [],
            "synthesis.inputs.top_module": "top",
            "synthesis.inputs.input_files": [str(tmp_path / f"{block}.v") for block in ("leaf", "top")],
            **{f"vlsi.inputs.hierarchical.{key}": value for key, value in
               (hierarchy if suffix else {"config_source": "none"}).items()},
        }

        def place(tool) -> bool:
            log, line = LOGS["syn" if isinstance(tool, NopSynth) else "par"]
            rundir = Path(tool.run_dir)
            (rundir / "pre_place").mkdir(exist_ok=True)
            (rundir / "pre_place" / "db").write_text("design")
            (rundir / log).write_text(line)
            if not (rundir / "latest").is_symlink():
                (rundir / "latest").symlink_to("pre_place")
            return not self.fails

        for tool in (NopSynth, NopPlaceAndRoute):
            monkeypatch.setattr(tool, "place", place, raising=False)
            monkeypatch.setattr(tool, "steps", property(lambda t: HammerTool.make_steps_from_methods([t.place])))

    def cli(self, action: str, *configs: Path, out: str = "out.json") -> int:
        project = self.tmp / "project.json"
        project.write_text(json.dumps(self.config))
        args = [action, "-o", str(self.tmp / out), "--obj_dir", str(self.obj), "--log", str(self.tmp / "log.txt")]
        with pytest.raises(SystemExit) as done:
            CLIDriver().main(args + [a for c in (*configs, project) for a in ("-p", str(c))])
        return done.value.code

    def attempt(self, stage: str, fails: bool) -> None:
        self.fails, inputs = fails, []
        if stage == "par":
            inputs = [self.tmp / "par-input.json"]
            assert self.cli("syn-to-par", self.obj / f"syn{self.suffix or '-rundir'}" / "syn-output-full.json",
                            out=inputs[0].name) == 0
        assert (self.cli(f"{stage}{self.suffix}", *inputs) != 0) is fails


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    def digest(paths, include_dirs=(), defines=(), top_module=None):
        return "0" * 64, []
    for name, value in (("HAMMER_PD_CACHE", "0"), ("HAMMER_PD_CACHE_LEDGER", "0"), ("HAMMER_SUBSTEP_RESUME", "1"),
                        ("HAMMER_DB_CHECKPOINTS", "1"), ("HAMMER_CHECKPOINT_STREAM", "0")):
        monkeypatch.setenv(name, value)
    for name in ("HAMMER_AIRFLOW_DESIGN", "HAMMER_AIRFLOW_WORKSPACE", "HAMMER_PD_PROJECT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(rtl_check, "digest_units", digest)
    monkeypatch.setattr(rtl_check, "digest_files", digest)


def _store(tmp_path: Path, *keys: str) -> None:
    (tmp_path / "checkpoint").write_text("design")
    for key in keys:
        pd_store.store_checkpoint(key, "synthesis", "place", tmp_path / "checkpoint")


@pytest.mark.parametrize("suffix", ["-leaf", ""], ids=["block", "flat"])
def test_syn_and_par_clear_their_checkpoints_when_they_finish(tmp_path, monkeypatch, suffix) -> None:
    build = Build(tmp_path, monkeypatch, suffix)
    _store(tmp_path, "teammate")
    for stage in ("syn", "par"):
        build.attempt(stage, fails=True)
        assert len(build.db.rows) == 2
        build.attempt(stage, fails=False)
        assert list(build.db.rows) == [("teammate", "place")]


@pytest.mark.parametrize("marker, left", [
    ({"stage_key": "block", "key_history": ["earlier"]}, ["parent"]),
    (None, ["block", "earlier"]),
], ids=["marker", "no marker"])
def test_the_marker_names_the_keys_to_clear(tmp_path, monkeypatch, marker, left) -> None:
    db = FakeCheckpointDB().install(monkeypatch)
    _store(tmp_path, "block", "earlier", "parent")
    monkeypatch.setattr(substep_resume, "_stage_key", lambda driver, stage: "parent")
    if marker:
        substep_resume.write_marker(str(tmp_path), marker)
    assert substep_resume.clear_checkpoint_db(None, "synthesis", rundir=str(tmp_path)) == 3 - len(left)
    assert [key for key, _ in db.rows] == left
