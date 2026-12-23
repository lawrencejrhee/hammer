import os
import shutil
import sys

import pytest

from tests.utils.mode_project import Project, age, files_in, settle

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("make") is None, reason="needs make")


@pytest.fixture
def built(tmp_path):
    p = Project(tmp_path / "vlsi", "sledgehammer")
    p.type("make buildfile")
    p.type("make par")
    settle(p.obj)
    return p


def test_only_the_config_changes_and_every_file_keeps_its_time(built) -> None:
    files = files_in(built.root)
    out = built.type("mode set hammer")
    after = {f: (f.stat().st_mtime_ns, f.read_bytes()) for f in files}
    assert [f.name for f in files if after[f] != files[f]] == ["tools.yml"]
    assert after[built.tools][0] == files[built.tools][0]
    assert "build/top: finished stages are kept" in out and "next: make syn, make par, ..." in out
    built.type("mode set sledgehammer")
    assert files_in(built.root) == files


def test_make_does_what_was_said_after_a_source_changed(built) -> None:
    os.utime(built.root / "top.v")
    out = built.type("mode set hammer")
    assert "make runs syn and the stages after it again: top.v is newer than the last syn" in out
    built.type("make par")
    assert built.runs()[2:] == ["run_synthesis plain", "run_par plain"]


def test_sledgehammer_runs_again_what_hammer_mode_ran(built) -> None:
    built.type("mode set hammer")
    built.type("make redo-par")
    settle(built.obj)
    out = built.type("mode set sledgehammer")
    assert "build/top: par and later stages run once more" in out
    assert built.runs()[2:] == ["run_par plain"]
    assert "finished stages are kept" in built.type("mode set hammer")


def test_sledgehammer_kept_no_record_of_a_build_that_was_always_in_hammer_mode(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "hammer")
    p.type("make buildfile")
    assert "stages" not in p.type("mode set sledgehammer").split("next:")[0]
    p.type("mode set hammer")
    p.type("make par")
    assert "build/top: syn and later stages run once more" in p.type("mode set sledgehammer")


def test_an_older_synthesis_that_was_kept_under_another_name_does_not_count(built) -> None:
    kept = built.obj / "syn-old"
    shutil.copytree(built.obj / "syn-rundir", kept)
    age(kept / "syn-output-full.json", 7200)
    assert "build/top: finished stages are kept" in built.type("mode set hammer")
    built.type("make par")
    assert len(built.runs()) == 2


@pytest.fixture
def blocks(tmp_path):
    """A finished build of a design that is made of blocks."""
    p = Project(tmp_path / "vlsi", "sledgehammer", blocks=True)
    p.type("make buildfile")
    p.type("make par-top")
    assert len(p.runs()) == 6
    settle(p.obj)
    return p


def test_a_design_of_blocks_keeps_its_stages_and_names_targets_that_it_has(blocks) -> None:
    out = blocks.type("mode set hammer")
    assert "build/top: finished stages are kept" in out
    for target in out.split("next: make ")[1].split(", ...")[0].split(", make "):
        blocks.type(f"make {target}")
    blocks.type("make par-top")
    assert len(blocks.runs()) == 6


@pytest.mark.parametrize("stage, run", [("syn", "run_synthesis plain"), ("par", "run_par plain")])
def test_a_block_whose_last_run_failed_is_named(blocks, stage, run) -> None:
    age(blocks.obj / f"{stage}-subb" / f"{stage}-output-full.json", 60)
    out = blocks.type("mode set hammer")
    assert f"the last {stage}-subb may have failed" in out and "suba" not in out.split("next:")[0]
    blocks.type(out.split("type ")[1].split("\n")[0])
    assert blocks.runs()[6:] == [run]


def test_a_block_whose_layout_was_opened_after_its_par_is_not_named(blocks) -> None:
    (blocks.obj / "par-subb" / "innovus.log").write_text("opened\n")
    assert "build/top: finished stages are kept" in blocks.type("mode set hammer")


def test_blocks_that_ran_in_hammer_mode_run_again_in_sledgehammer_mode(blocks) -> None:
    blocks.type("mode set hammer")
    blocks.type("make redo-par-suba")
    out = blocks.type("mode set sledgehammer")
    assert "build/top: par-suba and later stages run once more" in out


def test_blocks_that_sledgehammer_ran_last_do_not_run_once_more(blocks) -> None:
    blocks.type("mode set hammer")
    assert "run once more" not in blocks.type("mode set sledgehammer")


def test_blocks_that_shared_one_record_run_once_more(blocks) -> None:
    (blocks.obj / "master_database-top.json").rename(blocks.obj / "master_database.json")
    for block in ("suba", "subb"):
        (blocks.obj / f"master_database-{block}.json").unlink()
    blocks.type("mode set hammer")
    out = blocks.type("mode set sledgehammer")
    assert "build/top: syn-suba, syn-subb, syn-top and later stages run once more" in out


def test_a_stage_that_failed_after_it_had_finished_once_is_named(built) -> None:
    output = built.obj / "par-rundir" / "par-output-full.json"
    os.utime(output, (1_700_000_000, 1_700_000_000))
    records = built.obj / "master_database.json"
    text = records.read_text()
    assert '"par.needsToRerun": false' in text
    records.write_text(text.replace('"par.needsToRerun": false', '"par.needsToRerun": true'))
    assert "type make redo-par" in built.type("mode set hammer")
