"""A user's own database checkpoint resumes in the build dir that pushed it, automatically or by --from_step, with
its links as pushed."""
import pytest

from hammer.vlsi import substep_resume
from tests.utils import fake_checkpoint_db as team


@pytest.mark.parametrize("start", ["resume", "from_step"])
def test_a_users_own_checkpoint_resumes_with_its_links_as_pushed(tmp_path, monkeypatch, start):
    db = team.resume_env(monkeypatch)
    rundir = team.clone(tmp_path / "s1")
    team.push(monkeypatch, db, "s1", rundir, team.library(tmp_path))
    pushed = team.links(rundir / "pre_place_opt_design")
    for name in ("pre_floorplan_design", "pre_place_opt_design"):
        substep_resume._remove_checkpoint(str(rundir / name))

    warnings: list = []
    if start == "resume":
        plan = substep_resume.plan_resume(team.driver(warnings), "par", str(rundir), "par-output.json",
                                          "innovus.log")
        assert plan is not None and (plan["step"], plan["source"]) == ("place_opt_design", "database")
    else:
        assert substep_resume.ensure_step_checkpoint(team.driver(warnings), "par", str(rundir),
                                                     "place_opt_design", "innovus.log") == (True, "database")

    assert team.links(rundir / "pre_place_opt_design") == pushed
    assert pushed["libs/lef/sky130_scl_9T.tlef"] == f"{rundir.parent}/tech-sky130-cache/sky130_scl_9T.tlef"
    assert warnings == []
