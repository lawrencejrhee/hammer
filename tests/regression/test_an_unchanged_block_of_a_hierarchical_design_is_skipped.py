import copy
import functools
import hashlib
import json
from pathlib import Path
from typing import Dict, List, Sequence

import pytest

from hammer.config import HammerDatabase, config_src
from hammer.vlsi import CLIDriver, HammerDriver, pd_store, rtl_check

STAGES = ("syn", "par", "drc", "lvs")
# Every action reads the same defaults, and parsing them takes most of its time.
_parsed = functools.lru_cache(maxsize=None)(config_src.load_yaml)


def _own_file_only(paths, include_dirs=(), defines=(), top_module=None):
    """A digest that leaves out the blocks inside a block, so only what SledgeHammer keeps can rerun a parent."""
    sources = {Path(p).stem: Path(p).read_bytes() for p in paths}
    return hashlib.sha256(sources[top_module]).hexdigest(), []


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    for name in ("HAMMER_AIRFLOW_DESIGN", "HAMMER_AIRFLOW_RUN_ID", "AIRFLOW_CTX_DAG_RUN_ID"):
        monkeypatch.delenv(name, raising=False)
    # Keeps the values that hammer mode forces out of the next test.
    for name in ("HAMMER_PD_CACHE", "HAMMER_PD_CACHE_LEDGER", "HAMMER_DB_CHECKPOINTS"):
        monkeypatch.setenv(name, "0")
    monkeypatch.setattr(config_src, "load_yaml", lambda text: copy.deepcopy(_parsed(text)))
    monkeypatch.setattr(rtl_check, "digest_units", _own_file_only)
    monkeypatch.setattr(rtl_check, "digest_files", _own_file_only)


class Design:
    """A design on tools that do nothing, run as the DAG runs it: every stage of every block, children first."""

    def __init__(self, tmp_path: Path, monkeypatch, tree: Dict[str, List[str]], order: List[str]) -> None:
        self.tmp, self.obj, self.tree, self.order = tmp_path, tmp_path / "obj", tree, order
        for block in order:
            (tmp_path / f"{block}.v").write_text(f"module {block}; endmodule\n")
        hierarchy = {"config_source": "manual", "top_module": order[-1], "mode": "hierarchical", "constraints": [],
                     "manual_modules": [tree], "manual_placement_constraints": []}
        self.config = {
            "vlsi.core.technology": "hammer.technology.nop",
            "vlsi.core.build_system": "sledgehammer",
            **{f"vlsi.core.{tool}_tool": f"hammer.{tool}.nop" for tool in ("synthesis", "par", "drc", "lvs")},
            "vlsi.technology.extra_macro_sizes": [],
            "synthesis.inputs.top_module": order[-1],
            "synthesis.inputs.input_files": [str(tmp_path / f"{block}.v") for block in order],
            **{f"vlsi.inputs.hierarchical.{key}": value for key, value in
               (hierarchy if tree else {"config_source": "none"}).items()},
        }
        self.runs: List[str] = []
        for name, stage in (("run_synthesis", "syn"), ("run_par", "par"), ("run_drc", "drc"), ("run_lvs", "lvs")):
            def spy(driver, *args, _real=getattr(HammerDriver, name), _stage=stage, **kwargs):
                self.runs.append(f"{_stage}-{getattr(driver, _stage + '_tool').top_module}")
                return _real(driver, *args, **kwargs)
            monkeypatch.setattr(HammerDriver, name, spy)

    def record(self, block: str) -> Path:
        return self.obj / f"master_database-{block}.json"

    def cli(self, action: str, *configs: Path, out: str = "out.json", flags: tuple = ()) -> None:
        args = [action, "-o", str(self.tmp / out), "--obj_dir", str(self.obj), "--log", str(self.tmp / "log.txt")]
        with pytest.raises(SystemExit) as done:
            CLIDriver().main(args + [a for c in configs for a in ("-p", str(c))] + list(flags))
        assert done.value.code == 0, action

    def stage(self, stage: str, block: str, *flags: str) -> None:
        suffix = f"-{block}" if self.tree else ""
        project = self.tmp / "project.json"
        project.write_text(json.dumps(self.config))

        def output(of: str, at: str = suffix) -> Path:
            return self.obj / f"{of}{at or '-rundir'}" / f"{of}-output-full.json"
        made = f"{stage}{suffix}-input.json"
        if stage != "syn":
            before = "syn" if stage == "par" else "par"
            self.cli(f"{before}-to-{stage}", output(before), out=made)
        elif self.tree.get(block):
            self.cli("hier-par-to-syn", *[output("par", f"-{child}") for child in self.tree[block]], out=made)
        else:
            made = project.name
        self.cli(f"{stage}{suffix}", self.tmp / made, project, flags=flags)

    def run(self, stages: Sequence[str] = STAGES) -> List[str]:
        """The tools that a run of these stages of the whole design starts."""
        before = len(self.runs)
        for block in self.order:
            for stage in stages:
                self.stage(stage, block)
        return self.runs[before:]


def every_stage(*blocks: str) -> List[str]:
    return [f"{stage}-{block}" for block in blocks for stage in STAGES]


@pytest.fixture
def two(tmp_path, monkeypatch) -> Design:
    """A finished build of a block in a top."""
    d = Design(tmp_path, monkeypatch, {"top": ["leaf"]}, ["leaf", "top"])
    assert d.run() == every_stage("leaf", "top")
    return d


def test_an_unchanged_design_of_blocks_runs_nothing(two) -> None:
    records = {b: two.record(b).read_bytes() for b in two.order}
    assert two.run() == []
    assert {b: two.record(b).read_bytes() for b in two.order} == records
    assert not (two.obj / "master_database.json").exists()


def test_a_changed_block_runs_again_with_the_blocks_above_it_and_no_other(tmp_path, monkeypatch) -> None:
    d = Design(tmp_path, monkeypatch, {"top": ["mid", "other"], "mid": ["leaf"]}, ["leaf", "other", "mid", "top"])
    d.run(("syn", "par"))
    (tmp_path / "leaf.v").write_text("module leaf; wire w; endmodule\n")
    assert d.run(("syn", "par")) == ["syn-leaf", "par-leaf", "syn-mid", "par-mid", "syn-top", "par-top"]


def test_a_new_layout_of_a_block_marks_every_stage_above_it(two) -> None:
    two.stage("par", "leaf", "--force")
    above = json.loads(two.record("top").read_text())
    assert all(above[f"{stage}.needsToRerun"] is True for stage in STAGES)
    assert two.run() == ["drc-leaf", "lvs-leaf"] + every_stage("top")


def test_a_check_of_a_block_runs_nothing_above_it(two) -> None:
    two.stage("drc", "leaf", "--force")
    assert two.run() == []


def test_a_build_whose_blocks_shared_one_record_runs_once_more(two) -> None:
    shared = two.obj / "master_database.json"
    two.record("top").rename(shared)
    two.record("leaf").unlink()
    kept = shared.read_bytes()
    assert two.run() == every_stage("leaf", "top")
    assert two.run() == []
    assert shared.read_bytes() == kept


def test_a_flat_design_keeps_its_one_record(tmp_path, monkeypatch) -> None:
    d = Design(tmp_path, monkeypatch, {}, ["top"])
    assert d.run() == every_stage("top")
    kept = (d.obj / "master_database.json").read_bytes()
    assert d.run() == []
    assert (d.obj / "master_database.json").read_bytes() == kept
    assert [f.name for f in d.obj.glob("master_database*")] == ["master_database.json"]


def test_a_block_that_ran_in_hammer_mode_runs_again_with_the_blocks_above_it(two) -> None:
    two.config["vlsi.core.build_system"] = "hammer"
    two.stage("par", "leaf")
    two.config["vlsi.core.build_system"] = "sledgehammer"
    assert two.run() == ["par-leaf", "drc-leaf", "lvs-leaf"] + every_stage("top")


def test_a_block_without_its_rtl_goes_by_its_own_record(two, capsys) -> None:
    (two.tmp / "leaf.v").unlink()
    before = len(two.runs)
    two.stage("par", "leaf")
    assert "fingerprint recorded in master_database-leaf.json" in capsys.readouterr().out
    assert two.runs[before:] == []


@pytest.mark.parametrize("name, design", [("master_database.json", "chip"), ("master_database-leaf.json", "chip/leaf")])
def test_the_copy_in_postgres_is_kept_per_block(tmp_path, monkeypatch, name, design) -> None:
    kept = []
    monkeypatch.setenv("HAMMER_PD_CACHE", "1")
    monkeypatch.setenv("HAMMER_AIRFLOW_DESIGN", "chip")
    monkeypatch.setattr(pd_store, "store_artifact", lambda contents, kind, design: kept.append(design))
    monkeypatch.setattr(pd_store, "store_master_database", lambda design, contents: kept.append(design))
    HammerDatabase()._mirror_master_to_db(tmp_path / name, "{}")
    assert kept == [design, design]
