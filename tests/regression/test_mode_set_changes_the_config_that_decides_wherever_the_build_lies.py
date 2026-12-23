import getpass
import os
import shutil
import subprocess
import sys

import pytest

from tests.utils.mode_project import Project, files_in, made_build, type_line

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX links")


def _config(path, mode="sledgehammer"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"vlsi.core.build_system: {mode}\n")
    return path


@pytest.fixture
def here(tmp_path, monkeypatch):
    """A project whose build reads base.yml and then mine.yml, next to a config that no build reads."""
    project = tmp_path / "vlsi"
    for name in ("base.yml", "mine.yml", "unused.yml"):
        _config(project / name)
    monkeypatch.chdir(project)
    monkeypatch.setenv("AIRFLOW_HOME", str(tmp_path / "airflow"))
    for name in ("OBJ_DIR", "HAMMER_DAGS_FOLDER", "AIRFLOW__CORE__DAGS_FOLDER"):
        monkeypatch.delenv(name, raising=False)
    return project


def _modes(project) -> dict:
    return {f.stem: f.read_text().split()[-1] for f in project.glob("*.yml")}


ONLY_MINE = {"base": "sledgehammer", "mine": "hammer", "unused": "sledgehammer"}


def _in_build(here, monkeypatch):
    made_build(here / "build" / "top", here / "base.yml", here / "mine.yml")


def _deep(here, monkeypatch):
    made_build(here / "build" / "chip" / "run3" / "top", here / "base.yml", here / "mine.yml")


def _linked(here, monkeypatch):
    made_build(here.parent / "scratch" / "top", here / "base.yml", here / "mine.yml")
    (here / "build").symlink_to(here.parent / "scratch")


def _obj_dir_variable(here, monkeypatch):
    obj = made_build(here.parent / "scratch" / "top", here / "base.yml", here / "mine.yml")
    monkeypatch.setenv("OBJ_DIR", str(obj))


def _register(here, work_dir, obj):
    dags = here.parent / "airflow" / "dags"
    dags.mkdir(parents=True)
    (obj / "hammer_dag.py").write_text(f'WORK_DIR = "{work_dir}"\nOBJ_DIR = "{obj}"\n')
    (dags / f"sledgehammer_top_{getpass.getuser()}.py").symlink_to(obj / "hammer_dag.py")


def _registered(here, monkeypatch):
    obj = made_build(here.parent / "scratch" / "top", here / "base.yml", here / "mine.yml")
    _register(here, here, obj)


def _typed_in_a_rundir(here, monkeypatch):
    _in_build(here, monkeypatch)
    rundir = here / "build" / "top" / "syn-rundir"
    rundir.mkdir()
    (rundir / "syn-output-full.json").write_text('{"vlsi.core.build_system": "sledgehammer"}')
    monkeypatch.chdir(rundir)


def _typed_above_the_project(here, monkeypatch):
    _in_build(here, monkeypatch)
    monkeypatch.chdir(here.parent)


@pytest.mark.parametrize("layout", [_in_build, _deep, _linked, _obj_dir_variable, _registered, _typed_in_a_rundir,
                                    _typed_above_the_project], ids=lambda f: f.__name__.strip("_"))
def test_the_last_config_that_the_build_reads_changes_and_no_other(here, monkeypatch, layout) -> None:
    layout(here, monkeypatch)
    assert type_line(monkeypatch, "mode set hammer") == 0
    assert _modes(here) == ONLY_MINE


def test_a_linked_build_is_shown_the_way_you_reach_it(here, monkeypatch, capsys) -> None:
    _linked(here, monkeypatch)
    assert type_line(monkeypatch, "mode") == 0
    assert "] build/top is in sledgehammer mode, set in mine.yml\n" in capsys.readouterr().out


def test_a_linked_build_that_has_a_dag_too_counts_once(here, monkeypatch, capsys) -> None:
    _registered(here, monkeypatch)
    (here / "build").symlink_to(here.parent / "scratch")
    assert type_line(monkeypatch, "mode") == 0
    rows = [line for line in capsys.readouterr().out.splitlines() if "is in sledgehammer mode" in line]
    assert rows == ["[sledgehammer] build/top is in sledgehammer mode, set in mine.yml"]


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
@pytest.mark.parametrize("stage, blocks", [("par", False), ("par-suba", True)], ids=["flat", "blocks"])
def test_without_a_hammer_d_the_files_that_stages_wrote_are_no_configs(tmp_path, stage, blocks) -> None:
    p = Project(tmp_path / "vlsi", "sledgehammer", blocks=blocks)
    p.type("make buildfile")
    p.type(f"make {stage}")
    (p.obj / "hammer.d").unlink()
    assert "the mode is now hammer; it was sledgehammer (set in tools.yml)" in p.type("mode set hammer")


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
def test_behind_a_second_mount_only_the_config_changes(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "sledgehammer")
    p.type("make buildfile")
    p.type("make par")
    (tmp_path / "second").mkdir()
    there = "unshare -rm sh -c 'mount --bind vlsi second && cd second && {}'"
    if subprocess.run(["bash", "-c", there.format("true")], cwd=tmp_path, capture_output=True).returncode:
        pytest.skip("this user may not mount anything")
    before = files_in(p.obj)
    assert f"it was sledgehammer (set in {p.tools})\n" in p.type(there.format("mode set hammer"), cwd=tmp_path)
    assert files_in(p.obj) == before and "build_system: hammer " in p.tools.read_text()


def test_a_build_on_another_disk_can_be_named(here, monkeypatch) -> None:
    obj = made_build(here.parent / "scratch" / "top", here / "base.yml", here / "mine.yml")
    with pytest.raises(SystemExit, match="more than one config sets the mode"):
        type_line(monkeypatch, "mode set hammer")
    assert set(_modes(here).values()) == {"sledgehammer"}
    assert type_line(monkeypatch, f"mode set hammer {obj}") == 0
    assert _modes(here) == ONLY_MINE


def test_an_environment_config_decides_when_no_project_config_sets_it(here, monkeypatch) -> None:
    (here / "tools.yml").write_text("vlsi.core.max_threads: 2\n")
    made_build(here / "build" / "top", here / "tools.yml", f"-e {here / 'mine.yml'}")
    assert type_line(monkeypatch, "mode set hammer") == 0
    assert _modes(here)["mine"] == "hammer" and _modes(here)["base"] == "sledgehammer"


def test_a_config_that_only_one_stage_reads_changes_with_the_projects(here, monkeypatch) -> None:
    made_build(here / "build" / "top", here / "base.yml", one_stage=here / "mine.yml")
    assert type_line(monkeypatch, "mode set hammer") == 0
    assert _modes(here) == {"base": "hammer", "mine": "hammer", "unused": "sledgehammer"}


def test_a_config_that_the_makefile_puts_in_the_build_folder_can_decide(here, monkeypatch) -> None:
    made = _config(here / "build" / "top" / "made.yml")
    made_build(here / "build" / "top", here / "base.yml", made)
    assert type_line(monkeypatch, "mode set hammer") == 0
    assert "hammer" in made.read_text().split() and _modes(here)["base"] == "sledgehammer"


def test_a_linked_config_changes_in_the_file_it_links_to(here, monkeypatch, capsys) -> None:
    shared = _config(here.parent / "shared" / "tools.yml")
    (here / "mine.yml").unlink()
    (here / "mine.yml").symlink_to(shared)
    made_build(here / "build" / "top", here / "base.yml", here / "mine.yml")
    assert type_line(monkeypatch, "mode set hammer") == 0
    assert (here / "mine.yml").is_symlink() and "hammer" in shared.read_text().split()
    assert f"every build that reads {shared} is in hammer mode now" in capsys.readouterr().out


@pytest.mark.parametrize("broken", ["configs are gone", "config is not YAML"])
def test_an_old_build_that_no_longer_works_does_not_get_in_the_way(here, monkeypatch, broken) -> None:
    _in_build(here, monkeypatch)
    if broken == "config is not YAML":
        (here / "old.yml").write_text("vlsi.core.build_system: [\n")
    made_build(here / "build" / "a_old", here / "old.yml")
    assert type_line(monkeypatch, "mode set hammer") == 0
    (here / "old.yml").unlink(missing_ok=True)
    assert _modes(here) == ONLY_MINE


@pytest.mark.parametrize("below", ["a link", "a folder", "a folder with a DAG"])
def test_a_project_without_a_build_leaves_another_one_below_it_alone(here, monkeypatch, below) -> None:
    other = here / "block" if below != "a link" else here.parent / "other"
    theirs = _config(other / "tools.yml")
    obj = made_build(other / "build" / "top", theirs)
    if below == "a link":
        (here / "reference").symlink_to(other)
    if below == "a folder with a DAG":
        _register(here, other, obj)
    for project in (here, other):
        (project / "Makefile").touch()
    (here / "base.yml").unlink()
    (here / "unused.yml").unlink()
    assert type_line(monkeypatch, "mode set hammer") == 0
    assert _modes(here) == {"mine": "hammer"} and _modes(other) == {"tools": "sledgehammer"}
    made_build(here / "build" / "top", here / "mine.yml")
    assert type_line(monkeypatch, "mode set sledgehammer") == 0
    (here / "mine.yml").unlink()
    shutil.rmtree(here / "build")
    assert type_line(monkeypatch, "mode set hammer") == 0
    assert _modes(other) == {"tools": "hammer"}


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root may follow any link")
def test_a_link_that_you_may_not_follow_hides_nothing_else(here, monkeypatch) -> None:
    _in_build(here, monkeypatch)
    closed = here.parent / "closed"
    (closed / "pdk").mkdir(parents=True)
    (here / "pdk").symlink_to(closed / "pdk")
    closed.chmod(0)
    try:
        assert type_line(monkeypatch, "mode set hammer") == 0
    finally:
        closed.chmod(0o755)
    assert _modes(here) == ONLY_MINE


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
def test_two_builds_with_one_name_each_follow_their_own_config(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "sledgehammer")
    st = p.tools.stat()
    (p.root / "other.yml").write_text(p.tools.read_text())
    os.utime(p.root / "other.yml", ns=(st.st_atime_ns, st.st_mtime_ns))
    second = "OBJ_DIR=$PWD/build/second/top CONFS='other.yml design.yml'"
    for variables in ("", second):
        p.type(f"make buildfile {variables}")
        p.type(f"make syn-to-par {variables}")
    p.type("mode set hammer build/top")
    assert "build_system: hammer" in p.tools.read_text()
    assert "build_system: sledgehammer" in (p.root / "other.yml").read_text()
    p.type("make par")
    p.type(f"make par {second}")
    assert p.runs()[2:] == ["run_par plain", "run_par sledge"]
