"""A partner's database checkpoint for the same inputs resumes in this build dir, automatically or by --from_step,
with every absolute link into the partner's build dir or clone pointing at the same entry of this one, and links
elsewhere, relative links, links with '..' and the checkpoint's bytes as pushed."""
import pytest

from hammer.vlsi import substep_resume
from tests.utils import fake_checkpoint_db as team


@pytest.mark.parametrize("start", ["resume", "from_step"])
def test_a_partners_checkpoint_points_its_links_at_this_build_dir(tmp_path, monkeypatch, start):
    db = team.resume_env(monkeypatch)
    lib = team.library(tmp_path)
    rundir_a, rundir_b = team.clone(tmp_path / "s1"), team.clone(tmp_path / "s2")
    team.push(monkeypatch, db, "s1", rundir_a, lib)

    team.as_partner(monkeypatch, db, "s2", rundir_b)
    warnings: list = []
    if start == "resume":
        plan = substep_resume.plan_resume(team.driver(warnings), "par", str(rundir_b), "par-output.json",
                                          "innovus.log")
        assert plan is not None and (plan["step"], plan["source"]) == ("place_opt_design", "database")
    else:
        assert substep_resume.ensure_step_checkpoint(team.driver(warnings), "par", str(rundir_b),
                                                     "place_opt_design", "innovus.log") == (True, "database")

    restored, pushed = rundir_b / "pre_place_opt_design", rundir_a / "pre_place_opt_design"
    obj_a, obj_b, work_b = rundir_a.parent, rundir_b.parent, rundir_b.parent.parent
    assert team.links(restored) == {
        "libs/lef/sky130_scl_9T.tlef": f"{obj_b}/tech-sky130-cache/sky130_scl_9T.tlef",
        "libs/lef/sky130_scl_9T.lef": f"{lib}/sky130_scl_9T.lef",
        "libs/lef/sram.lef": f"{work_b}/srams/sram.lef",
        "libs/lef/tech.lef": "sky130_scl_9T.tlef",
        "libs/lef/dotdot.lef": f"{obj_a}/syn-rundir/../tech-sky130-cache/sky130_scl_9T.tlef",
        "libs/mmmc/riscv_top.mapped.sdc": f"{obj_b}/syn-rundir/riscv_top.mapped.sdc",
        "libs/mmmc/clock.sdc": f"{rundir_b}/clock_constraints_fragment.sdc",
    }
    assert (restored / "libs" / "lef" / "tech.lef").read_text() == "VERSION 5.8 ; # s2\n"
    assert (restored / "libs" / "mmmc" / "riscv_top.mapped.sdc").read_text() == "create_clock -period 10 clock # s2\n"
    assert team.files(restored) == team.files(pushed)
    assert warnings == []
