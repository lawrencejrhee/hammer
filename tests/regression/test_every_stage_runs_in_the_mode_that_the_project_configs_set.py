import json
import os
import shutil
import sys

import pytest

from tests.utils.mode_project import Project, made_build

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("make") is None, reason="needs make")


def _edit(p: Project, old: str, new: str) -> None:
    """Change the mode by hand, and leave the file's time as it was so that make does not redo synthesis."""
    st = p.tools.stat()
    p.tools.write_text(p.tools.read_text().replace(f"build_system: {old}", f"build_system: {new}"))
    os.utime(p.tools, ns=(st.st_atime_ns, st.st_mtime_ns))


@pytest.mark.parametrize("before", ["sledgehammer", "make"])
def test_make_par_in_hammer_mode_keeps_the_synthesis_of_the_other_mode(tmp_path, before) -> None:
    p = Project(tmp_path / "vlsi", before)
    p.type("make buildfile")
    p.type("make syn-to-par")
    p.type("mode set hammer")
    p.type("make par")
    assert p.runs() == ["run_synthesis sledge", "run_par plain"]


def test_a_stage_after_mode_set_sledgehammer_runs_with_its_features_on(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "hammer")
    p.type("make buildfile")
    p.type("make syn-to-par")
    p.type("mode set sledgehammer")
    p.type("make par")
    assert p.runs() == ["run_synthesis plain", "run_par sledge"]


@pytest.mark.parametrize("folder", ["{tmp}/scratch/top", "{tmp}/linked/top", "{tmp}/vlsi/build/chip/run3/top"],
                         ids=["elsewhere", "through-a-link", "deep"])
def test_an_edit_of_the_config_is_enough_wherever_the_build_lies(tmp_path, folder) -> None:
    (tmp_path / "disk").mkdir()
    (tmp_path / "linked").symlink_to(tmp_path / "disk")
    p = Project(tmp_path / "vlsi", "sledgehammer")
    obj = f"OBJ_DIR={folder.format(tmp=tmp_path)}"
    p.type(f"make buildfile {obj}")
    p.type(f"make syn-to-par {obj}")
    _edit(p, "sledgehammer", "hammer")
    p.type(f"make par {obj}")
    assert p.runs() == ["run_synthesis sledge", "run_par plain"]


def test_a_config_given_after_the_earlier_stage_decides(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "sledgehammer")
    p.type("make buildfile")
    p.type("make syn-to-par")
    (p.root / "mine.yml").write_text("vlsi.core.build_system: hammer\n")
    p.type("make par HAMMER_EXTRA_ARGS='-p mine.yml'")
    assert p.runs() == ["run_synthesis sledge", "run_par plain"]


def test_a_stage_after_one_that_ran_before_any_mode_was_set_follows_too(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "hammer")
    with_mode, st = p.tools.read_text(), p.tools.stat()
    p.tools.write_text("".join(line for line in with_mode.splitlines(True) if "build_system" not in line))
    p.type("./driver -p tools.yml -p design.yml --obj_dir build/top syn")
    p.type("./driver -p build/top/syn-rundir/syn-output-full.json -o build/top/par-input.json --obj_dir build/top "
           "syn-to-par")
    assert "build_system" not in (p.obj / "par-input.json").read_text()
    p.tools.write_text(with_mode)
    os.utime(p.tools, ns=(st.st_atime_ns, st.st_mtime_ns))
    p.type("make buildfile")
    p.type("make par")
    assert p.runs() == ["run_synthesis sledge", "run_par plain"]


def test_without_the_file_that_buildfile_makes_a_stage_keeps_the_mode_it_was_handed(tmp_path) -> None:
    p = Project(tmp_path / "vlsi", "sledgehammer")
    p.type("make buildfile")
    p.type("make syn-to-par")
    _edit(p, "sledgehammer", "hammer")
    (p.obj / "hammer.d").unlink()
    p.type("./driver -p build/top/par-input.json --obj_dir build/top par")
    assert p.runs() == ["run_synthesis sledge", "run_par sledge"]


@pytest.mark.parametrize("handed, now", [("sledgehammer", "hammer"), ("hammer", "sledgehammer")])
def test_a_stage_of_an_airflow_run_never_changes_to_hammer_mode(tmp_path, handed, now) -> None:
    p = Project(tmp_path / "vlsi", handed)
    p.type("make buildfile")
    p.type("make syn-to-par")
    _edit(p, handed, now)
    p.type("make par", HAMMER_AIRFLOW_RUN_ID="manual__1")
    assert p.runs()[-1] == "run_par sledge"


def test_files_that_stages_hand_on_are_known_through_links_too(tmp_path) -> None:
    from hammer.shell import project_mode
    real = tmp_path / "scratch" / "top"
    for folder in (real, tmp_path / "other_disk", tmp_path / "vlsi"):
        folder.mkdir(parents=True)
    (tmp_path / "vlsi" / "build").symlink_to(tmp_path / "scratch")
    (real / "par-rundir").symlink_to(tmp_path / "other_disk")
    obj = tmp_path / "vlsi" / "build" / "top"
    for given in (obj, real):
        for path in (obj / "par-input.json", obj / "par-rundir" / "par-output-full.json", real / "syn-a-input.json"):
            assert project_mode.is_handed_on(str(path), str(given)), (path, given)
        for path in (obj / "sram_generator-output.json", tmp_path / "vlsi" / "a-input.json", tmp_path / "x.yml"):
            assert not project_mode.is_handed_on(str(path), str(given)), (path, given)


def test_the_last_config_that_sets_the_mode_decides_and_its_older_names_count(tmp_path) -> None:
    from hammer.shell import project_mode

    def config(name, text):
        (tmp_path / name).write_text(text)
        return str(tmp_path / name)
    first = config("a.yml", "vlsi.core.build_system: airflow\n")
    last = config("b.json", json.dumps({"vlsi": {"core": {"build_system": "legacy"}}}))
    other = config("c.yml", "# build_system is set elsewhere\nx.y: 1\n")
    assert project_mode.mode_of([first, last, other]) == "make"
    assert project_mode.mode_of([last, first]) == "sledgehammer"
    assert project_mode.mode_of([other]) == "none"
    assert project_mode.mode_of([config("d.yml", "x: hammer\nvlsi.core: {build_system: x, build_system_meta: "
                                                 "lazycrossref}\n")]) is None


def test_the_project_configs_come_from_the_build_with_environment_configs_first(tmp_path) -> None:
    from hammer.shell import project_mode
    obj = made_build(tmp_path / "top", "/p/tools.yml", "-e /p/env.yml", "/p/design.yml", one_stage="/p/syn_only.yml")
    project = ["/p/env.yml", "/p/tools.yml", "/p/design.yml"]
    assert project_mode.config_lists(str(obj)) == [project, project + ["/p/syn_only.yml"]]


@pytest.mark.parametrize("copied, expected", [
    ("chip", "chip2/vlsi/tools.yml"),
    ("chip/vlsi/build", "chip/vlsi/tools.yml"),
    ("chip/vlsi/build/top", "chip/vlsi/tools.yml"),
])
def test_a_copied_build_reads_the_configs_that_were_copied_with_it(tmp_path, copied, expected) -> None:
    from hammer.shell import project_mode
    obj = made_build(tmp_path / "chip" / "vlsi" / "build" / "top", tmp_path / "chip/vlsi/tools.yml", "/shared/pdk.yml")
    shutil.copytree(tmp_path / copied, tmp_path / f"{copied}2")
    copy = str(obj).replace(str(tmp_path / copied), str(tmp_path / f"{copied}2"))
    assert project_mode.moved_from(copy) == str(obj) and project_mode.moved_from(str(obj)) == ""
    assert project_mode.config_lists(copy) == [[str(tmp_path / expected), "/shared/pdk.yml"]]
