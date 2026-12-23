import shutil
import sys

import pytest

from hammer.shell import sledgehammer_cli
from tests.utils.mode_project import MAKEFILES, Project, age, files_in, made_build, settle, type_line

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("make") is None, reason="needs make")


@pytest.fixture(params=MAKEFILES)
def p(tmp_path, request):
    """A project with a finished build in sledgehammer mode."""
    p = Project(tmp_path / "vlsi", "sledgehammer", MAKEFILES[request.param])
    p.type("make buildfile")
    p.type("make par")
    settle(p.obj)
    return p


@pytest.mark.parametrize("copy", ["cp -r", "cp -a"])
def test_a_copy_changes_its_own_config_and_runs_in_its_own_folder(p, copy) -> None:
    p.type(f"{copy} vlsi vlsi2", cwd=p.root.parent)
    first, there = files_in(p.root), p.root.parent / "vlsi2"
    age(there, 600)
    out = p.type("mode set hammer", cwd=there)
    assert "(set in tools.yml)" in out and f"build/top: copied or moved here from {p.obj}" in out
    p.type("make par", cwd=there)
    assert p.runs()[2:] == ["run_synthesis plain", "run_par plain"]
    assert f"--obj_dir {there}/build/top " in (there / "build" / "top" / "hammer.d").read_text()
    assert files_in(p.root) == first


def test_beside_a_build_that_the_copy_made_itself_the_copied_one_works_in_the_copy_too(p) -> None:
    p.type("cp -a vlsi vlsi2", cwd=p.root.parent)
    first, there = files_in(p.root), p.root.parent / "vlsi2"
    p.type("make par OBJ_DIR=$PWD/build/new", cwd=there)
    settle(there / "build" / "new")
    assert "build/new: finished stages are kept" in p.type("mode set hammer", cwd=there)
    p.type("make par OBJ_DIR=$PWD/build/new", cwd=there)
    assert len(p.runs()) == 4
    p.type("make redo-par", cwd=there)
    assert p.runs()[4:] == ["run_par plain"] and files_in(p.root) == first


def test_a_build_folder_with_a_new_name_starts_again_there(p) -> None:
    named = p.obj.rename(p.obj.parent / "big")
    assert f"build/big: copied or moved here from {p.obj}, so make starts again" in p.type("mode set hammer")
    p.type("make par OBJ_DIR=$PWD/build/big")
    assert p.runs()[2:] == ["run_synthesis plain", "run_par plain"] and not p.obj.exists() and named.exists()


def test_a_moved_project_changes_both_ways(p) -> None:
    there = p.root.rename(p.root.parent / "vlsi2")
    p.type("mode set hammer", cwd=there)
    p.type("make par", cwd=there)
    settle(there)
    assert "next: sledgehammer buildfile" in p.type("mode set sledgehammer", cwd=there)
    p.type("sledgehammer buildfile", cwd=there)
    assert [dag for dag in p.dags() if dag.exists()] == [there / "build" / "top" / "hammer_dag.py"]
    p.type("make par", cwd=there)
    assert p.runs()[2:] == ["run_synthesis plain", "run_par plain"]


RENAMED = "mv vlsi2/tools.yml vlsi2/mine.yml && sed -i.bak s/tools.yml/mine.yml/ vlsi2/Makefile"


@pytest.mark.parametrize("then", ["true", RENAMED], ids=["as-it-is", "with-a-renamed-config"])
@pytest.mark.parametrize("makefile", MAKEFILES)
def test_sledgehammer_buildfile_makes_the_dag_of_a_copy(tmp_path, makefile, then) -> None:
    p = Project(tmp_path / "vlsi", "sledgehammer", MAKEFILES[makefile])
    p.type("make buildfile")
    settle(p.obj)
    p.type(f"cp -a vlsi vlsi2 && {then}", cwd=tmp_path)
    first, there = files_in(p.root), tmp_path / "vlsi2"
    p.type("sledgehammer buildfile", cwd=there)
    assert p.dags() == [p.obj / "hammer_dag.py", there / "build" / "top" / "hammer_dag.py"]
    assert f'WORK_DIR = "{there}"' in p.dags()[1].read_text() and files_in(p.root) == first


def test_a_config_that_has_a_new_name_in_the_copy_is_still_found_there(p) -> None:
    p.type(f"cp -r vlsi vlsi2 && {RENAMED}", cwd=p.root.parent)
    first, there = files_in(p.root), p.root.parent / "vlsi2"
    age(there, 600)
    assert "(set in mine.yml)" in p.type("mode set hammer", cwd=there)
    p.type("make par", cwd=there)
    assert p.runs()[2:] == ["run_synthesis plain", "run_par plain"] and files_in(p.root) == first


def test_a_copy_whose_builds_were_put_aside_changes_its_own_config(p) -> None:
    p.type("cp -r vlsi vlsi2 && mv vlsi2/build vlsi2/old-builds", cwd=p.root.parent)
    first, there = files_in(p.root), p.root.parent / "vlsi2"
    assert "(set in tools.yml)" in p.type("mode set hammer", cwd=there)
    assert files_in(p.root) == first


@pytest.fixture
def here(tmp_path, monkeypatch):
    """Makes a project whose build reads this config, moves or copies it, and goes to where it is then."""
    monkeypatch.setenv("AIRFLOW_HOME", str(tmp_path / "airflow"))

    def go(config, then) -> None:
        config.parent.mkdir(parents=True)
        config.write_text("vlsi.core.build_system: sledgehammer\n")
        made_build(tmp_path / "home" / "me" / "vlsi" / "build" / "top", config)
        there = tmp_path / "scratch" / "me"
        then(tmp_path / "home" / "me", there)
        monkeypatch.chdir(there / "vlsi")
    return go


@pytest.mark.parametrize("then", [shutil.move, shutil.copytree], ids=["moved", "copied"])
def test_a_config_from_outside_the_project_is_still_the_same_one(tmp_path, monkeypatch, here, then) -> None:
    config = tmp_path / "home" / "shared" / "lab.yml"
    (tmp_path / "scratch").mkdir()
    here(config, then)
    (tmp_path / "scratch" / "me" / "vlsi" / "unused.yml").write_text("vlsi.core.build_system: make\n")
    assert type_line(monkeypatch, "mode set hammer") == 0
    assert config.read_text() == "vlsi.core.build_system: hammer\n"
    assert "make" in (tmp_path / "scratch" / "me" / "vlsi" / "unused.yml").read_text()


def test_a_config_beside_the_project_that_was_copied_along_is_the_copys_own(tmp_path, monkeypatch, here) -> None:
    config = tmp_path / "home" / "me" / "shared" / "lab.yml"
    here(config, shutil.copytree)
    assert type_line(monkeypatch, "mode set hammer") == 0
    assert "sledgehammer" in config.read_text()
    assert (tmp_path / "scratch" / "me" / "shared" / "lab.yml").read_text() == "vlsi.core.build_system: hammer\n"


def test_a_copy_whose_config_folder_has_a_new_name_leaves_the_first_one_alone(tmp_path, monkeypatch, here) -> None:
    config = tmp_path / "home" / "me" / "vlsi" / "confs" / "tools.yml"
    here(config, shutil.copytree)
    renamed = shutil.move("confs", "configs")
    assert type_line(monkeypatch, "mode set hammer") == 0
    assert "sledgehammer" in config.read_text()
    with open(f"{renamed}/tools.yml") as f:
        assert f.read() == "vlsi.core.build_system: hammer\n"


def test_a_kept_copy_of_the_build_folder_does_not_count(p) -> None:
    kept = shutil.copytree(p.obj, p.obj.parent / "top_kept")
    before = files_in(kept)
    out = p.type("mode set hammer")
    assert "build/top: finished stages are kept" in out and "top_kept" not in out
    assert files_in(kept) == before


def test_a_run_in_the_first_one_does_not_hold_up_the_copy(tmp_path, monkeypatch) -> None:
    config = tmp_path / "vlsi" / "tools.yml"
    obj = made_build(tmp_path / "vlsi" / "build" / "top", config)
    config.write_text("vlsi.core.build_system: sledgehammer\n")
    (obj / ".sledgehammer-run.lock").write_text("{}")
    shutil.copytree(tmp_path / "vlsi", tmp_path / "vlsi2")
    monkeypatch.setenv("AIRFLOW_HOME", str(tmp_path / "airflow"))
    monkeypatch.setattr(sledgehammer_cli, "_load_secrets", lambda: None)
    monkeypatch.setattr(sledgehammer_cli, "_run_lock", lambda obj_dir: ("live", "a run works here"))
    monkeypatch.chdir(tmp_path / "vlsi2")
    assert type_line(monkeypatch, "mode set hammer") == 0
    monkeypatch.chdir(tmp_path / "vlsi")
    with pytest.raises(SystemExit, match="a run works here"):
        type_line(monkeypatch, "mode set hammer")
    assert "sledgehammer" in config.read_text() and "hammer\n" in (tmp_path / "vlsi2" / "tools.yml").read_text()
