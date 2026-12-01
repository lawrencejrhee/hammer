"""A par checkpoint pushed by hand with studio checkpoints-push from a shell resumes the pusher's rerun with its links
as pushed, and a partner's resume with its links pointing at the partner's build dir."""
import argparse
import os

import pytest

from hammer.shell import pd_store_cli
from hammer.vlsi import substep_resume
from tests.utils import fake_checkpoint_db as team


def _hand_push(monkeypatch, db, user, rundir, lib):
    team.as_partner(monkeypatch, db, user, rundir, workspace=False, design=False)
    log = team.driver([])
    substep_resume.record_attempt(log, "par", str(rundir), None, log_name="innovus.log")
    team.innovus_writes(rundir, "floorplan_design", lib, 1000)
    team.innovus_writes(rundir, "place_opt_design", lib, 2000)
    args = argparse.Namespace(rundir=os.path.join("build", "par-rundir"), stage="par", step=None, key=None,
                              design=None, module=None, project=None)
    assert pd_store_cli._cmd_checkpoints_push(args) == 0


@pytest.mark.parametrize("start", ["resume", "from_step"])
def test_the_pushers_rerun_resumes_from_a_hand_pushed_checkpoint(tmp_path, monkeypatch, start):
    db = team.resume_env(monkeypatch)
    rundir = team.clone(tmp_path / "s1")
    _hand_push(monkeypatch, db, "s1", rundir, team.library(tmp_path))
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


def test_a_partner_resumes_a_hand_pushed_checkpoint_in_their_own_build_dir(tmp_path, monkeypatch):
    db = team.resume_env(monkeypatch)
    lib = team.library(tmp_path)
    rundir_a, rundir_b = team.clone(tmp_path / "s1"), team.clone(tmp_path / "s2")
    _hand_push(monkeypatch, db, "s1", rundir_a, lib)

    team.as_partner(monkeypatch, db, "s2", rundir_b)
    plan = substep_resume.plan_resume(team.driver([]), "par", str(rundir_b), "par-output.json", "innovus.log")

    assert plan is not None and plan["step"] == "place_opt_design"
    links = team.links(rundir_b / "pre_place_opt_design")
    assert links["libs/lef/sky130_scl_9T.tlef"] == f"{rundir_b.parent}/tech-sky130-cache/sky130_scl_9T.tlef"
    assert links["libs/mmmc/riscv_top.mapped.sdc"] == f"{rundir_b.parent}/syn-rundir/riscv_top.mapped.sdc"
    assert links["libs/lef/sram.lef"] == f"{rundir_b.parent.parent}/srams/sram.lef"
    assert links["libs/lef/sky130_scl_9T.lef"] == f"{lib}/sky130_scl_9T.lef"
