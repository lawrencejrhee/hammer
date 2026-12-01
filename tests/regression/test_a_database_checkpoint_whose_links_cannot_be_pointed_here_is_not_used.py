"""A partner's database checkpoint whose links into the partner's build dir cannot be pointed at this one is not
used: the stage starts from scratch with a warning naming the link, or --from_step says why it cannot start there,
and nothing of the checkpoint is left in the rundir."""
import os

import pytest

from hammer.vlsi import substep_resume
from tests.utils import fake_checkpoint_db as team


@pytest.mark.parametrize("start", ["resume", "from_step"])
def test_a_checkpoint_whose_links_cannot_be_pointed_here_is_not_used(tmp_path, monkeypatch, start):
    db = team.resume_env(monkeypatch)
    lib = team.library(tmp_path)
    rundir_a, rundir_b = team.clone(tmp_path / "s1"), team.clone(tmp_path / "s2")
    team.push(monkeypatch, db, "s1", rundir_a, lib)
    real_symlink = os.symlink

    def symlink(src, dst, *args, **kwargs):
        if os.path.basename(os.fspath(dst)).startswith(".sky130_scl_9T.tlef."):
            raise PermissionError(13, "Permission denied", os.fspath(dst))
        return real_symlink(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "symlink", symlink)
    team.as_partner(monkeypatch, db, "s2", rundir_b)
    warnings: list = []
    if start == "resume":
        assert substep_resume.plan_resume(team.driver(warnings), "par", str(rundir_b), "par-output.json",
                                          "innovus.log") is None
        assert len(warnings) == 1 and "libs/lef/sky130_scl_9T.tlef" in warnings[0] and "from scratch" in warnings[0]
    else:
        ok, detail = substep_resume.ensure_step_checkpoint(team.driver(warnings), "par", str(rundir_b),
                                                           "place_opt_design", "innovus.log")
        assert not ok and "libs/lef/sky130_scl_9T.tlef" in detail
    assert sorted(p.name for p in rundir_b.iterdir()) == ["clock_constraints_fragment.sdc"]
