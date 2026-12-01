"""A par checkpoint pushed by a run that names no workspace, as with HAMMER_NO_PER_USER_WORKSPACE, names the build
dir holding its rundir, so the pusher's rerun resumes from it with its links as pushed and a partner's resume points
its links at the partner's build dir."""
import pytest

from hammer.vlsi import substep_resume
from tests.utils import fake_checkpoint_db as team


@pytest.mark.parametrize("start", ["resume", "from_step"])
def test_the_pushers_rerun_resumes_from_it_with_its_links_as_pushed(tmp_path, monkeypatch, start):
    db = team.resume_env(monkeypatch)
    rundir = team.clone(tmp_path / "s1")
    team.push(monkeypatch, db, "s1", rundir, team.library(tmp_path), workspace=False)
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
    assert warnings == []


def test_a_partner_resumes_it_with_its_links_pointing_at_their_build_dir(tmp_path, monkeypatch):
    db = team.resume_env(monkeypatch)
    lib = team.library(tmp_path)
    rundir_a, rundir_b = team.clone(tmp_path / "s1"), team.clone(tmp_path / "s2")
    team.push(monkeypatch, db, "s1", rundir_a, lib, workspace=False)
    row = db.rows[(team.KEY, "place_opt_design")]
    assert (row["workspace"], row["design"]) == (str(rundir_a.parent.parent), "build")

    team.as_partner(monkeypatch, db, "s2", rundir_b, workspace=False)
    plan = substep_resume.plan_resume(team.driver([]), "par", str(rundir_b), "par-output.json", "innovus.log")

    assert plan is not None and plan["step"] == "place_opt_design"
    links = team.links(rundir_b / "pre_place_opt_design")
    assert links["libs/lef/sky130_scl_9T.tlef"] == f"{rundir_b.parent}/tech-sky130-cache/sky130_scl_9T.tlef"
    assert links["libs/mmmc/riscv_top.mapped.sdc"] == f"{rundir_b.parent}/syn-rundir/riscv_top.mapped.sdc"
    assert links["libs/lef/sram.lef"] == f"{rundir_b.parent.parent}/srams/sram.lef"
    assert links["libs/lef/sky130_scl_9T.lef"] == f"{lib}/sky130_scl_9T.lef"
