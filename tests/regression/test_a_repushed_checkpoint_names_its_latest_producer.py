"""A checkpoint pushed again for the same inputs and step names the role, workspace and design of that last push,
so a partner restoring it points the links at their own build dir rather than at the earlier pusher's."""
import os

from hammer.vlsi import pd_store, substep_resume
from tests.utils import fake_checkpoint_db as team


def test_a_partners_repush_names_the_partner_and_restores_into_this_build_dir(tmp_path, monkeypatch):
    db = team.resume_env(monkeypatch)
    lib = team.library(tmp_path)
    rundir_a, rundir_b, rundir_c = (team.clone(tmp_path / user) for user in ("s1", "s2", "s4"))
    team.push(monkeypatch, db, "s1", rundir_a, lib)
    team.push(monkeypatch, db, "s2", rundir_b, lib)

    rec = pd_store.fetch_checkpoint(team.KEY)
    assert rec is not None
    assert (rec["owner"], rec["workspace"], rec["design"]) == ("s2", str(rundir_b.parent.parent), "build")
    assert len(db.rows) == 1

    team.as_partner(monkeypatch, db, "s4", rundir_c)
    plan = substep_resume.plan_resume(team.driver([]), "par", str(rundir_c), "par-output.json", "innovus.log")
    assert plan is not None and plan["step"] == "place_opt_design"
    restored = rundir_c / "pre_place_opt_design"
    assert (restored / "riscv_top.enc.dat").read_text() == f"place_opt_design written in {rundir_b}\n"
    assert os.readlink(restored / "libs" / "lef" / "sky130_scl_9T.tlef") == \
        f"{rundir_c.parent}/tech-sky130-cache/sky130_scl_9T.tlef"
    assert os.readlink(restored / "libs" / "lef" / "sram.lef") == f"{rundir_c.parent.parent}/srams/sram.lef"


def test_a_repush_that_names_no_workspace_keeps_none_of_the_earlier_pushers(tmp_path, monkeypatch):
    db = team.resume_env(monkeypatch)
    lib = team.library(tmp_path)
    rundir_a, rundir_b, rundir_c = (team.clone(tmp_path / user) for user in ("s1", "s2", "s4"))
    team.push(monkeypatch, db, "s1", rundir_a, lib)
    team.as_partner(monkeypatch, db, "s2", rundir_b)
    team.innovus_writes(rundir_b, "place_opt_design", lib, 2000)
    pd_store.store_checkpoint(team.KEY, "par", "place_opt_design", rundir_b / "pre_place_opt_design", design="build")

    rec = pd_store.fetch_checkpoint(team.KEY)
    assert rec is not None
    assert (rec["owner"], rec["workspace"], rec["design"]) == ("s2", None, "build")

    team.as_partner(monkeypatch, db, "s4", rundir_c)
    warnings: list = []
    assert substep_resume.plan_resume(team.driver(warnings), "par", str(rundir_c), "par-output.json",
                                      "innovus.log") is None
    assert not os.path.lexists(rundir_c / "pre_place_opt_design") and len(warnings) == 1
