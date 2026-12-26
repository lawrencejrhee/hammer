import shutil
import sys

import pytest

from tests.utils.mode_project import MAKEFILE, MAKEFILES, Project, made_build, settle

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("make") is None, reason="needs make")


def _renamed(tmp_path, mode, makefile) -> Project:
    """A finished build whose tools.yml is called mine.yml since."""
    p = Project(tmp_path / "vlsi", mode, makefile)
    p.type("make buildfile")
    p.type("make par")
    settle(p.obj)
    p.type("mv tools.yml mine.yml && sed -i.bak s/tools.yml/mine.yml/ Makefile")
    return p


@pytest.mark.parametrize("makefile", MAKEFILES)
def test_make_goes_on_and_keeps_the_finished_stages(tmp_path, makefile) -> None:
    p = _renamed(tmp_path, "sledgehammer", MAKEFILES[makefile])
    p.type("mode set hammer")
    assert "build_system: hammer " in (p.root / "mine.yml").read_text()
    p.type("make par")
    assert "mine.yml" in (p.obj / "hammer.d").read_text() and len(p.runs()) == 2


@pytest.mark.parametrize("makefile", MAKEFILES)
def test_sledgehammer_buildfile_makes_the_dag(tmp_path, makefile) -> None:
    p = _renamed(tmp_path, "hammer", MAKEFILES[makefile])
    p.type("mode set sledgehammer")
    assert "registered sledgehammer_vlsi.build.top_" in p.type("sledgehammer buildfile")


def test_where_another_config_sets_it_too_buildfile_settles_which_one_counts(tmp_path) -> None:
    p = _renamed(tmp_path, "sledgehammer", MAKEFILE)
    (p.root / "unused.yml").write_text("vlsi.core.build_system: make\n")
    assert "Run buildfile first" in p.type("! mode set hammer")
    p.type("make buildfile")
    p.type("mode set hammer")
    assert "build_system: hammer " in (p.root / "mine.yml").read_text()
    assert (p.root / "unused.yml").read_text() == "vlsi.core.build_system: make\n"


@pytest.mark.parametrize("one_stage", [None, "syn.yml"])
def test_another_config_that_the_build_reads_is_not_taken_for_the_one_that_is_gone(tmp_path, one_stage) -> None:
    p = Project(tmp_path / "vlsi", "sledgehammer")
    others = [p.root / "common.yml", p.root / "syn.yml"]
    for other in others:
        other.write_text("vlsi.core.build_system: make\n")
    made_build(p.obj, others[0], p.root / "gone.yml", p.root / "design.yml", one_stage=one_stage)
    assert "Run buildfile first" in p.type("! mode set hammer")
    assert [other.read_text() for other in others] == ["vlsi.core.build_system: make\n"] * 2


def test_a_project_that_moved_while_its_build_stayed_gets_its_dag_too(tmp_path) -> None:
    disk = tmp_path / "disk" / "top"
    p = Project(tmp_path / "vlsi", "hammer", MAKEFILE.replace("$(abspath build/top)", str(disk)))
    p.type("make buildfile")
    settle(disk)
    there = p.root.rename(tmp_path / "vlsi2")
    p.type("mode set sledgehammer", cwd=there)
    assert "registered sledgehammer_disk.top_" in p.type("sledgehammer buildfile", cwd=there)
    assert f'WORK_DIR = "{there}"' in p.dags()[0].read_text()
