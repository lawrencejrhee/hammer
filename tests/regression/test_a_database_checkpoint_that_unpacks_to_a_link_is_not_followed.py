"""A partner's database checkpoint that unpacks to a link rather than a directory is neither walked nor used: the stage
starts from scratch with a warning or --from_step says why it cannot start there, the link is removed, and nothing
it pointed at changes."""
import os

import pytest

from hammer.vlsi import pd_store, substep_resume
from tests.utils import fake_checkpoint_db as team


@pytest.mark.parametrize("start", ["resume", "from_step"])
def test_a_checkpoint_that_unpacks_to_a_link_is_not_followed(tmp_path, monkeypatch, start):
    db = team.resume_env(monkeypatch)
    rundir_a, rundir_b = team.clone(tmp_path / "s1"), team.clone(tmp_path / "s2")
    elsewhere = rundir_b.parent / "elsewhere"
    (elsewhere / "libs").mkdir(parents=True)
    tlef = rundir_a.parent / "tech-sky130-cache" / "sky130_scl_9T.tlef"
    (elsewhere / "libs" / "sky130_scl_9T.tlef").symlink_to(tlef)
    team.as_partner(monkeypatch, db, "s1", rundir_a)
    (rundir_a / "pre_place_opt_design").symlink_to(elsewhere)
    pd_store.store_checkpoint(team.KEY, "par", "place_opt_design", rundir_a / "pre_place_opt_design",
                              workspace=str(rundir_a.parent.parent), design="build")

    team.as_partner(monkeypatch, db, "s2", rundir_b)
    warnings: list = []
    if start == "resume":
        assert substep_resume.plan_resume(team.driver(warnings), "par", str(rundir_b), "par-output.json",
                                          "innovus.log") is None
        assert len(warnings) == 1 and "pre_place_opt_design" in warnings[0] and "from scratch" in warnings[0]
    else:
        ok, detail = substep_resume.ensure_step_checkpoint(team.driver(warnings), "par", str(rundir_b),
                                                           "place_opt_design", "innovus.log")
        assert not ok and "not a plain directory" in detail
    assert os.readlink(elsewhere / "libs" / "sky130_scl_9T.tlef") == str(tlef)
    assert sorted(p.name for p in rundir_b.iterdir()) == ["clock_constraints_fragment.sdc"]
