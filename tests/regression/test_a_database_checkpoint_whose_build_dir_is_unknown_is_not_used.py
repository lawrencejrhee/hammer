"""A database checkpoint directory whose row does not name the workspace and design it was pushed from is not used,
so the stage starts from scratch with a warning or --from_step says why it cannot start there, and nothing of it is
left in the rundir, while a single-file checkpoint, which holds no links, still resumes."""
import pytest

from hammer.vlsi import pd_store, substep_resume
from tests.utils import fake_checkpoint_db as team


@pytest.mark.parametrize("start", ["resume", "from_step"])
@pytest.mark.parametrize("unknown", ["workspace", "design"])
def test_a_checkpoint_whose_row_names_no_build_dir_is_not_used(tmp_path, monkeypatch, start, unknown):
    db = team.resume_env(monkeypatch)
    lib = team.library(tmp_path)
    rundir_a, rundir_b = team.clone(tmp_path / "s1"), team.clone(tmp_path / "s2")
    team.push(monkeypatch, db, "s1", rundir_a, lib)
    db.rows[(team.KEY, "place_opt_design")][unknown] = None

    team.as_partner(monkeypatch, db, "s2", rundir_b)
    warnings: list = []
    if start == "resume":
        assert substep_resume.plan_resume(team.driver(warnings), "par", str(rundir_b), "par-output.json",
                                          "innovus.log") is None
        assert len(warnings) == 1 and "pre_place_opt_design" in warnings[0] and "from scratch" in warnings[0]
    else:
        ok, detail = substep_resume.ensure_step_checkpoint(team.driver(warnings), "par", str(rundir_b),
                                                           "place_opt_design", "innovus.log")
        assert not ok and "cannot be used here" in detail and "build directory" in detail
    assert sorted(p.name for p in rundir_b.iterdir()) == ["clock_constraints_fragment.sdc"]


def test_a_single_file_checkpoint_needs_no_build_dir(tmp_path, monkeypatch):
    db = team.resume_env(monkeypatch)
    pushed = tmp_path / "pre_syn_map"
    pushed.write_bytes(b"genus db\n")
    pd_store.store_checkpoint(team.KEY, "synthesis", "syn_map", pushed)
    rundir = team.clone(tmp_path / "s2").parent / "syn-rundir"
    team.as_partner(monkeypatch, db, "s2", rundir)

    plan = substep_resume.plan_resume(team.driver([]), "synthesis", str(rundir), "syn-output.json", "genus.log")

    assert plan is not None and (plan["step"], plan["source"]) == ("syn_map", "database")
    assert (rundir / "pre_syn_map").read_bytes() == b"genus db\n"
