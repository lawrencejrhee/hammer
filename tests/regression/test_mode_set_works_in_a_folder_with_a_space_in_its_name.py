import shutil
import sys

import pytest

from tests.utils.mode_project import MAKEFILE, Project, files_in, settle

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("make") is None, reason="needs make")


@pytest.fixture
def p(tmp_path):
    """A project in sledgehammer mode. make has no targets with a space, so its OBJ_DIR is a relative one."""
    p = Project(tmp_path / "my chip" / "vlsi", "sledgehammer", MAKEFILE.replace("$(abspath build/top)", "build/top"))
    assert "registered sledgehammer_vlsi.build.top_" in p.type("sledgehammer buildfile")
    settle(p.obj)
    return p


def test_its_dag_is_made_once_and_its_mode_is_known(p) -> None:
    before = files_in(p.obj)
    p.type("sledgehammer buildfile")
    assert files_in(p.obj) == before
    assert "build/top is in sledgehammer mode, set in tools.yml" in p.type("mode")


def test_the_next_stage_runs_in_the_new_mode(p) -> None:
    p.type("./driver -p tools.yml -p design.yml --obj_dir build/top syn")
    p.type("./driver -p build/top/syn-rundir/syn-output-full.json -o build/top/par-input.json --obj_dir build/top "
           "syn-to-par")
    assert "build/top: finished stages are kept" in p.type("mode set hammer")
    p.type("./driver -p build/top/par-input.json --obj_dir build/top par")
    assert p.runs() == ["run_synthesis sledge", "run_par plain"]
