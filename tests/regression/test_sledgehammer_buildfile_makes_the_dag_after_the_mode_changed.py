import getpass
import os
import shutil
import sys

import pytest

from hammer.shell import sledgehammer_mode
from tests.utils.mode_project import MAKEFILE, MAKEFILES, Project, age, files_in, settle

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("make") is None, reason="needs make")


def test_a_build_made_in_hammer_mode_gets_its_dag(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "hammer")
    p.type("make buildfile")
    p.type("make syn-to-par")
    settle(p.obj)
    assert "next: sledgehammer buildfile" in p.type("mode set sledgehammer")
    assert p.dags() == []
    assert "registered sledgehammer_vlsi.build.top_" in p.type("sledgehammer buildfile")
    assert p.dags() == [p.obj / "hammer_dag.py"]
    assert "next: sledgehammer syn" in p.type("mode set sledgehammer")
    p.type("make par")
    assert p.runs() == ["run_synthesis plain", "run_par sledge"]


def test_a_build_outside_the_project_gets_its_dag_too(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "hammer")
    outside = tmp_path / "scratch" / "top"
    p.type(f"make buildfile OBJ_DIR={outside}")
    settle(outside)
    assert "next: sledgehammer buildfile" in p.type(f"mode set sledgehammer {outside}")
    p.type(f"sledgehammer buildfile OBJ_DIR={outside}")
    assert p.dags() == [outside / "hammer_dag.py"]


@pytest.mark.parametrize("makefile", MAKEFILES)
@pytest.mark.parametrize("given", ["in the Makefile", "on the command line"])
def test_a_build_that_only_make_knows_the_place_of_gets_its_dag(tmp_path, makefile, given) -> None:
    text = MAKEFILES[makefile].replace("$(abspath build/top)", "$(DISK)/top")
    disk = tmp_path / "disk"
    p = Project(tmp_path / "vlsi", "hammer", f"DISK = {disk}\n{text}" if given == "in the Makefile" else text)
    variable = "" if given == "in the Makefile" else f"DISK={disk}"
    p.type(f"make buildfile {variable}")
    p.type(f"make par {variable}")
    settle(disk)
    p.type("mode set sledgehammer")
    assert "registered sledgehammer_disk.top_" in p.type(f"sledgehammer buildfile {variable}")
    assert p.dags() == [disk / "top" / "hammer_dag.py"]
    settle(disk)
    before = files_in(disk)
    p.type(f"sledgehammer buildfile {variable}")
    assert files_in(disk) == before and not list(disk.rglob("*.old"))


def test_a_makefile_that_hands_its_targets_on_to_the_projects_gets_the_dag_too(tmp_path) -> None:
    p = Project(tmp_path / "chip" / "vlsi", "hammer")
    chip = p.root.parent
    (chip / "Makefile").write_text(".PHONY: buildfile\nbuildfile:\n\t$(MAKE) -C vlsi $@\n")
    p.type("make buildfile", cwd=chip)
    settle(p.obj)
    p.type("mode set sledgehammer", cwd=chip)
    assert "registered sledgehammer_vlsi.build.top_" in p.type("sledgehammer buildfile", cwd=chip)
    assert p.dags() == [p.obj / "hammer_dag.py"]


def test_a_makefile_that_includes_the_file_twice_gets_the_dag_too(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "hammer", MAKEFILE + "-include $(wildcard build/*/hammer.d)\n")
    p.type("make buildfile")
    settle(p.obj)
    p.type("mode set sledgehammer")
    assert "registered sledgehammer_vlsi.build.top_" in p.type("sledgehammer buildfile")


def test_a_dag_with_a_name_of_its_own_is_made_once(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "sledgehammer")
    with open(p.root / "design.yml", "a") as f:
        f.write("vlsi.core.airflow_dag_id: mychip\n")
    age(p.root / "design.yml", 3600)
    p.type("sledgehammer buildfile")
    settle(p.obj)
    before = files_in(p.obj)
    p.type("sledgehammer buildfile")
    assert p.dags() == [p.obj / "hammer_dag.py"] and files_in(p.obj) == before


def test_a_dag_that_goes_to_a_folder_airflow_does_not_read_is_made_once(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "sledgehammer")
    with open(p.root / "design.yml", "a") as f:
        f.write(f"vlsi.core.airflow_dags_folder: {tmp_path}/elsewhere\n")
    # This command's own clock is a minute slow, so what make builds is newer than its start whatever the real one does.
    slow = "import time\nnow = time.time_ns\ntime.time_ns = lambda: now() - 60 * 10**9\nimport sys\n"
    command = tmp_path / "bin" / "sledgehammer"
    command.write_text(command.read_text().replace("import sys\n", slow, 1))
    out = p.type("sledgehammer buildfile")
    assert "vlsi.core.airflow_dags_folder, if set" in out and "makes its files again" not in out


def test_a_second_build_gets_its_dag_and_until_then_is_the_one_to_make(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "sledgehammer")
    p.type("make buildfile OBJ_DIR=$PWD/build/small")
    p.type("mode set hammer")
    p.type("make buildfile OBJ_DIR=$PWD/build/big")
    settle(p.root / "build")
    assert "next: sledgehammer buildfile for build/big (with" in p.type("mode set sledgehammer")
    p.type("sledgehammer buildfile OBJ_DIR=$PWD/build/big")
    assert [dag.parent.name for dag in p.dags()] == ["big", "small"]
    assert "next: sledgehammer syn" in p.type("mode set sledgehammer")


def test_the_dag_of_another_user_is_not_yours(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "sledgehammer")
    p.type("make buildfile")
    for link in (p.airflow / "dags").iterdir():
        link.rename(link.with_name("sledgehammer_top_somebody_else.py"))
    assert "next: sledgehammer buildfile" in p.type("mode set sledgehammer")


def test_when_make_fails_the_build_still_has_the_file_it_had(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "hammer")
    p.type("make buildfile")
    settle(p.obj)
    before = files_in(p.obj)
    p.type("mode set sledgehammer")
    design = p.root / "design.yml"
    st = design.stat()
    design.write_text(design.read_text().replace("technology.nop", "technology.missing"))
    os.utime(design, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert "No module named" in p.type("! sledgehammer buildfile")
    assert files_in(p.obj)[p.obj / "hammer.d"] == before[p.obj / "hammer.d"]
    assert not list(p.obj.glob("*.old")) and p.dags() == []


def test_when_one_file_cannot_be_set_aside_the_others_stay_where_they_are(tmp_path) -> None:
    first, gone = tmp_path / "hammer.d", tmp_path / "gone" / "hammer.d"
    first.touch()
    with pytest.raises(FileNotFoundError):
        with sledgehammer_mode.set_aside([str(first), str(gone)]):
            pass
    assert list(tmp_path.iterdir()) == [first]


def test_setting_it_there_and_back_needs_no_new_dag(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "sledgehammer")
    p.type("make buildfile")
    age(p.obj / "hammer.d", 60)
    p.type("mode set hammer")
    assert "next: sledgehammer syn" in p.type("mode set sledgehammer")
    dag, listed = p.obj / "hammer_dag.py", p.obj / "hammer.d"
    before = dag.stat().st_mtime_ns, listed.stat().st_mtime_ns
    p.type("sledgehammer buildfile")
    assert (dag.stat().st_mtime_ns, listed.stat().st_mtime_ns) == before


def test_a_dag_older_than_the_last_buildfile_is_made_again(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "sledgehammer")
    p.type("make buildfile")
    settle(p.obj)
    age(p.obj / "hammer_dag.py", 60)
    p.type("mode set hammer")
    (p.root / "extra.yml").write_text("vlsi.core.max_threads: 3\n")
    more = "CONFS='tools.yml design.yml extra.yml'"
    p.type(f"make buildfile {more}")
    assert "extra.yml" not in (p.obj / "hammer_dag.py").read_text()
    age(p.root, 600)
    assert "next: sledgehammer buildfile" in p.type("mode set sledgehammer")
    p.type(f"sledgehammer buildfile {more}")
    assert "extra.yml" in (p.obj / "hammer_dag.py").read_text()


def test_two_builds_whose_folders_have_one_name_are_both_registered(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "sledgehammer")
    second = p.root / "build" / "second" / "top"
    both = [second / "hammer_dag.py", p.obj / "hammer_dag.py"]
    p.type("make buildfile")
    p.type(f"make buildfile OBJ_DIR={second}")
    assert p.dags() == both
    settle(p.root / "build")
    before = files_in(p.root / "build")
    p.type("sledgehammer buildfile")
    p.type(f"sledgehammer buildfile OBJ_DIR={second}")
    assert p.dags() == both and files_in(p.root / "build") == before


def test_a_dag_that_is_named_after_the_last_folder_only_is_made_again(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "sledgehammer")
    short, full = (f"sledgehammer_{name}_{getpass.getuser()}" for name in ("top", "vlsi.build.top"))
    st, text = p.tools.stat(), p.tools.read_text()
    p.tools.write_text(f"{text}vlsi.core.airflow_dag_id: {short}\n")
    p.type("make buildfile")
    p.tools.write_text(text)
    os.utime(p.tools, ns=(st.st_atime_ns, st.st_mtime_ns))
    settle(p.obj)
    assert os.listdir(p.airflow / "dags") == [f"{short}.py"]
    assert "next: sledgehammer buildfile" in p.type("mode set sledgehammer")
    assert f"registered {full}" in p.type("sledgehammer buildfile")
    assert os.listdir(p.airflow / "dags") == [f"{full}.py"]
    before = files_in(p.obj)
    assert "next: sledgehammer syn" in p.type("mode set sledgehammer")
    p.type("sledgehammer buildfile")
    assert files_in(p.obj) == before


def test_a_config_can_name_the_dag_after_the_last_folder_only(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "sledgehammer")
    short, st = f"sledgehammer_top_{getpass.getuser()}", p.tools.stat()
    p.tools.write_text(f"{p.tools.read_text()}vlsi.core.airflow_dag_id: {short}\n")
    os.utime(p.tools, ns=(st.st_atime_ns, st.st_mtime_ns))
    p.type("make buildfile")
    settle(p.obj)
    before = files_in(p.obj)
    assert "next: sledgehammer syn" in p.type("mode set sledgehammer")
    p.type("sledgehammer buildfile")
    assert files_in(p.obj) == before and os.listdir(p.airflow / "dags") == [f"{short}.py"]


def test_a_build_that_make_did_not_make_again_keeps_its_time(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "sledgehammer")
    p.type(f"make buildfile OBJ_DIR={p.root}/build/other")
    p.type("make buildfile")
    settle(p.root / "build")
    for dag in p.dags():
        dag.unlink()
    times = {name: (p.root / "build" / name / "hammer.d").stat().st_mtime_ns for name in ("other", "top")}
    p.type("sledgehammer buildfile")
    after = {name: (p.root / "build" / name / "hammer.d").stat().st_mtime_ns for name in times}
    assert after["other"] == times["other"] and after["top"] != times["top"]
    assert (p.obj / "hammer_dag.py").is_file() and not (p.root / "build" / "other" / "hammer_dag.py").exists()


def test_in_the_other_modes_buildfile_leaves_make_to_decide(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "hammer")
    p.type("make buildfile")
    before = (p.obj / "hammer.d").stat().st_mtime_ns
    out = p.type("sledgehammer buildfile")
    assert "make generated no DAG" in out and "mode set sledgehammer" in out
    assert (p.obj / "hammer.d").stat().st_mtime_ns == before
