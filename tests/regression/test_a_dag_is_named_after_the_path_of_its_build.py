import getpass
import json
import os
import re
import sys
from types import SimpleNamespace

import pytest

from hammer.shell import pd_store_cli, sledgehammer_cli, sledgehammer_mode
from hammer.shell.dags_folder import dag_id_of
from hammer.vlsi import HammerDriver, HammerDriverOptions, run_liveness, time_tracking
from hammer.vlsi.design_share import ShareError, dag_id_for
from hammer.vlsi.hammer_build_systems import build_airflow_dag

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
RISCV, SPRING = "sledgehammer_riscv151.build_u", "sledgehammer_spring.build_u"


@pytest.fixture
def home(tmp_path, monkeypatch):
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("USER", "u")
    monkeypatch.setattr(getpass, "getuser", lambda: "u")
    return folder


@pytest.fixture
def projects(home, monkeypatch, capsys):
    """buildfile(<project>) makes that project's DAG and gives what it printed; dags() is what is registered."""
    dags = home / "hammer" / "dags"
    monkeypatch.setenv("HAMMER_DAGS_FOLDER", str(dags))
    monkeypatch.delenv("OBJ_DIR", raising=False)

    def buildfile(project: str, build: str = "build", **settings) -> str:
        root = home / project
        root.mkdir(parents=True, exist_ok=True)
        (root / "top.v").write_text("module Top(input a, output b); assign b = a; endmodule\n")
        (root / "top.yml").write_text(json.dumps({
            "vlsi.core.technology": "hammer.technology.nop",
            "vlsi.core.synthesis_tool": "hammer.synthesis.nop",
            "vlsi.core.par_tool": "hammer.par.nop",
            "synthesis.inputs.top_module": "Top",
            "synthesis.inputs.input_files": ["top.v"], **settings}))
        monkeypatch.chdir(root)
        driver = HammerDriver(HammerDriverOptions(environment_configs=[], project_configs=["top.yml"],
                                                  log_file=str(root / "log.txt"), obj_dir=str(root / build)))
        build_airflow_dag(driver, lambda e: None)
        return capsys.readouterr().out

    def registered(folder=dags) -> dict:
        found = {}
        for link in sorted(folder.iterdir()):
            dag = link.resolve()
            assert re.findall(r"^    dag_id='(.*)',$", dag.read_text(), re.M) == [link.name[:-len(".py")]]
            found[link.name[:-len(".py")]] = str(dag.parent.relative_to(home.resolve()))
        return found

    def find(project: str, obj_dir=None, top=None) -> str:
        monkeypatch.chdir(home / project)
        return sledgehammer_cli._find_build(obj_dir, top, "u", str(dags), "test")[2]

    return SimpleNamespace(buildfile=buildfile, dags=registered, find=find, home=home, folder=dags)


def test_every_project_has_a_dag_of_its_own(projects) -> None:
    for project in ("riscv151", "spring", "riscv151"):
        assert "NOTE" not in projects.buildfile(project)
    assert projects.dags() == {RISCV: "riscv151/build", SPRING: "spring/build"}


def test_a_build_has_the_same_name_in_every_checkout(projects, monkeypatch) -> None:
    projects.buildfile("riscv151")
    own = projects.home / "spring" / "hammer" / "dags"
    monkeypatch.setenv("HAMMER_DAGS_FOLDER", str(own))
    projects.buildfile("riscv151")
    projects.buildfile("spring")
    assert projects.dags(own) == {RISCV: "riscv151/build", SPRING: "spring/build"} and set(projects.dags()) == {RISCV}


def test_the_name_is_the_path_from_the_home_folder_on(home, monkeypatch) -> None:
    assert dag_id_of(home / "chip" / "vlsi" / "build" / "a.B-Top", "u") == "sledgehammer_chip.vlsi.build.a.B-Top_u"
    assert dag_id_of(home / "build", "u") == "sledgehammer_build_u"
    assert dag_id_of(home / "build", "u@berkeley") == "sledgehammer_build_u_berkeley"
    (home.parent / "link").symlink_to(home)
    assert dag_id_of(home.parent / "link" / "chip" / "build", "u") == "sledgehammer_chip.build_u"
    monkeypatch.setenv("HOME", str(home.parent / "link"))
    assert dag_id_of(home / "chip" / "build", "u") == "sledgehammer_chip.build_u"


def test_outside_the_home_folder_the_name_is_the_whole_path(monkeypatch) -> None:
    monkeypatch.setenv("HOME", "/no/users/u")
    assert dag_id_of("/no/scratch/u/chip/build", "u") == "sledgehammer_no.scratch.u.chip.build_u"
    assert dag_id_of("/no/users/u2/chip/build", "u") == "sledgehammer_no.users.u2.chip.build_u"


def test_a_name_that_cannot_be_the_path_itself_is_still_one_build_only(home) -> None:
    paths = [home / "my chip" / "build", home / "my_chip" / "build", home / "my+chip" / "build",
             home / "a" / ("x" * 90) / ("y" * 90) / "build", home / "b" / ("x" * 90) / ("y" * 90) / "build",
             home / os.fsdecode(b"caf\xe9") / "build"]
    names = [dag_id_of(path, "u") for path in paths]
    assert len(set(names)) == len(names) and names[1] == "sledgehammer_my_chip.build_u"
    assert re.fullmatch(r"sledgehammer_[0-9a-f]{8}\.my_chip\.build_u", names[0])
    for name in names:
        assert re.fullmatch(r"[A-Za-z0-9_.-]{1,200}", name) and name.endswith("build_u")


def test_each_project_finds_its_own_dag(projects, monkeypatch) -> None:
    projects.buildfile("riscv151")
    projects.buildfile("spring")
    assert projects.find("riscv151") == RISCV and projects.find("spring") == SPRING
    assert projects.find("riscv151", str(projects.home / "spring" / "build")) == SPRING
    assert projects.find("spring", os.path.join("..", "riscv151", "build")) == RISCV
    (projects.home / "riscv151" / "other").symlink_to(projects.home / "spring" / "build")
    assert projects.find("riscv151", "other") == SPRING
    (projects.home / "third" / "build" / "syn").mkdir(parents=True)
    with pytest.raises(SystemExit, match="no DAG registered for .*/third/build/syn.\n.*third.build.syn_u.py"):
        projects.find("third")
    monkeypatch.setenv("OBJ_DIR", str(projects.home / "spring" / "build"))
    assert projects.find("third") == SPRING


@pytest.mark.parametrize("name", ["build", "spring/build/", "spring.build", "{home}/spring/build", "../spring/build"])
def test_t_takes_the_path_of_a_build_or_the_end_of_it(projects, name) -> None:
    projects.buildfile("riscv151")
    projects.buildfile("spring")
    assert projects.find("spring", top=name.format(home=projects.home)) == SPRING


def test_a_build_below_a_folder_with_a_space_in_its_name_is_found_too(projects) -> None:
    projects.buildfile("my chip")
    projects.buildfile("my_chip")
    dags = {folder: dag_id for dag_id, folder in projects.dags().items()}
    assert dags["my_chip/build"] == "sledgehammer_my_chip.build_u" and len(dags) == 2
    for project in ("my chip", "my_chip"):
        assert projects.find(project) == projects.find(project, "build") == dags[f"{project}/build"]
        assert projects.find("", top=str(projects.home / project / "build")) == dags[f"{project}/build"]
    (projects.home / "elsewhere").mkdir()
    for project in ("my chip", "elsewhere"):
        assert projects.find(project, top="my chip/build") == dags["my chip/build"]


def test_t_with_the_name_of_several_builds_lists_them(projects, monkeypatch) -> None:
    for project in ("riscv151", "spring"):
        projects.buildfile(project)
    projects.buildfile("spring", "old/build")
    assert projects.find("riscv151", top="build") == RISCV
    (projects.home / "elsewhere").mkdir()
    with pytest.raises(SystemExit, match="called build. Say which: riscv151.build, spring.build, spring.old.build$"):
        projects.find("elsewhere", top="build")
    assert projects.find("elsewhere", top="old/build") == "sledgehammer_spring.old.build_u"
    assert projects.find("elsewhere", str(projects.home / "spring" / "build"), "build") == SPRING
    with pytest.raises(SystemExit, match="is registered for .*/riscv151/build, not .*/spring/build"):
        projects.find("elsewhere", str(projects.home / "spring" / "build"), "riscv151/build")
    with pytest.raises(SystemExit, match=r"no DAG registered for third\.build"):
        projects.find("elsewhere", top="third/build")
    asked = []
    monkeypatch.setattr(sledgehammer_cli, "_airflow", lambda *a, **k: asked.append(a[2]) or (0, "", ""))
    sledgehammer_cli._cmd_status(["--design", "spring/build"])
    assert asked == [SPRING]


def test_t_means_a_build_of_this_directory_before_any_other(projects) -> None:
    for project in ("e2e", "vlsi"):
        projects.buildfile(project, "build/gcd")
    assert projects.find("e2e", top="gcd") == "sledgehammer_e2e.build.gcd_u"
    assert projects.find("vlsi", top="gcd") == "sledgehammer_vlsi.build.gcd_u"
    with pytest.raises(SystemExit, match="no DAG registered for cd"):
        projects.find("vlsi", top="cd")


def test_t_with_the_whole_path_means_that_build_although_other_paths_end_like_it(projects) -> None:
    projects.buildfile("spring")
    projects.buildfile("old/spring")
    (projects.home / "elsewhere").mkdir()
    assert projects.find("elsewhere", top="spring/build") == SPRING
    assert projects.find("elsewhere", top="old/spring/build") == "sledgehammer_old.spring.build_u"


def test_a_build_that_is_named_after_its_last_folder_only_is_a_choice_like_the_others(projects) -> None:
    projects.buildfile("e2e", "build-sky130/gcd", **{"vlsi.core.airflow_dag_id": "sledgehammer_gcd_u"})
    assert projects.find("", top="gcd") == "sledgehammer_gcd_u"
    projects.buildfile("e2e", "build-asap7/gcd")
    sky130 = projects.home / "e2e" / "build-sky130" / "gcd"
    for project, top, asked in (("e2e", "gcd", "Say which"), ("", "gcd", "Say which"), ("e2e", None, "this directory")):
        with pytest.raises(SystemExit, match=f"{asked}: e2e.build-asap7.gcd, {sky130}"):
            projects.find(project, top=top)
    for top in (str(sky130), "build-sky130/gcd"):
        assert projects.find("e2e", top=top) == "sledgehammer_gcd_u"
    with pytest.raises(ShareError, match="more than one of your builds is called gcd"):
        pd_store_cli._shared_dag_file("gcd", None)


@pytest.mark.parametrize("top, made", [("build/top", False), ("build/", False), ("build", True)])
def test_a_build_folder_typed_here_means_no_other_build(projects, top, made) -> None:
    projects.buildfile("riscv151", top)
    here = projects.home / "spring" / top
    here.mkdir(parents=True)
    if made:
        (here / "hammer.d").write_text("")
    with pytest.raises(SystemExit, match=f"no DAG registered for {top.strip('/').replace('/', '.')}"):
        projects.find("spring", top=top)


def test_a_build_with_two_links_in_the_dags_folder_is_one_build(projects) -> None:
    projects.buildfile("riscv151")
    (projects.folder / "sledgehammer_second_u.py").symlink_to(projects.home / "riscv151" / "build" / "hammer_dag.py")
    assert projects.find("", top="riscv151/build") == projects.find("riscv151", top="build") == RISCV


def test_t_takes_the_path_that_a_link_leads_to(projects) -> None:
    (projects.home / "disk" / "chips").mkdir(parents=True)
    (projects.home / "link").symlink_to(projects.home / "disk" / "chips")
    (projects.home / "elsewhere").mkdir()
    projects.buildfile("link/spring")
    for name in ("chips/spring/build", "../link/spring/build"):
        assert projects.find("elsewhere", top=name) == "sledgehammer_disk.chips.spring.build_u"


def test_a_project_whose_name_begins_like_another_one_does_not_take_its_dag(projects) -> None:
    projects.buildfile("spring2")
    (projects.home / "spring").mkdir()
    with pytest.raises(SystemExit, match="could not work out obj_dir"):
        projects.find("spring")


def test_files_that_are_no_dag_of_a_build_are_left_out(projects) -> None:
    projects.buildfile("riscv151")
    projects.buildfile("e2e", **{"vlsi.core.airflow_dag_id": "a_name_that_is_not_sledgehammers_u"})
    (projects.folder / "sledgehammer_by_hand_u.py").write_text("")
    assert projects.find("hammer", top="build") == RISCV
    with pytest.raises(SystemExit, match="no DAG registered for .*/e2e/build"):
        projects.find("e2e", "build")


def test_a_folder_that_is_no_build_does_not_hide_the_design_of_its_name(projects) -> None:
    projects.buildfile("vlsi", "build/gcd")
    (projects.home / "vlsi" / "gcd").mkdir()
    assert projects.find("vlsi", top="gcd") == "sledgehammer_vlsi.build.gcd_u"


def test_t_takes_the_folder_of_a_build_whose_dag_has_another_name(projects) -> None:
    projects.buildfile("e2e", "build/gcd")
    projects.buildfile("gcd-from-ann", "build/gcd", **{"vlsi.core.airflow_dag_id": dag_id_for("gcd", "ann", "u")})
    assert projects.find("gcd-from-ann", top="gcd") == projects.find("", top="gcd-from-ann/build/gcd") \
        == dag_id_for("gcd", "ann", "u")
    assert projects.find("e2e", top="gcd") == "sledgehammer_e2e.build.gcd_u"


def test_t_takes_whole_folders_only(projects) -> None:
    projects.buildfile("chip", "build/my.gcd")
    projects.buildfile("chip", "my-build")
    for name in ("gcd", "build"):
        with pytest.raises(SystemExit, match=f"no DAG registered for {name}"):
            projects.find("chip", top=name)
    assert projects.find("chip", top="my.gcd") == "sledgehammer_chip.build.my.gcd_u"


def test_obj_dir_from_the_environment_says_which_build_of_this_directory(projects, monkeypatch) -> None:
    for pdk in ("asap7", "sky130"):
        projects.buildfile("e2e", f"build-{pdk}/gcd")
    monkeypatch.setenv("OBJ_DIR", "build-sky130/gcd")
    assert projects.find("e2e") == "sledgehammer_e2e.build-sky130.gcd_u"
    monkeypatch.setenv("OBJ_DIR", "build")
    with pytest.raises(SystemExit, match="Pick one with -t <design>"):
        projects.find("e2e")


def test_the_build_of_another_user_is_not_one_of_the_choices(projects) -> None:
    projects.buildfile("riscv151")
    (projects.home / "elsewhere").mkdir()
    theirs = projects.home / "theirs" / "build" / "hammer_dag.py"
    theirs.parent.mkdir(parents=True)
    theirs.write_text(f'OBJ_DIR = "{theirs.parent}"\n')
    (projects.folder / "sledgehammer_theirs.build_v.py").symlink_to(theirs)
    assert projects.find("elsewhere", top="build") == projects.find("", top="build") == RISCV
    with pytest.raises(SystemExit, match="no DAG registered for .*theirs/build"):
        projects.find("elsewhere", str(theirs.parent))


def test_a_build_that_is_gone_is_not_one_of_the_choices(projects) -> None:
    projects.buildfile("riscv151")
    projects.buildfile("spring")
    (projects.home / "riscv151" / "build").rename(projects.home / "riscv151" / "put-aside")
    (projects.home / "elsewhere").mkdir()
    assert projects.find("elsewhere", top="build") == SPRING
    assert "WARNING" not in projects.buildfile("e2e")


def test_a_dags_folder_with_the_dag_itself_in_it_keeps_it(projects, monkeypatch) -> None:
    monkeypatch.setenv("HAMMER_DAGS_FOLDER", str(projects.home / "riscv151" / "build"))
    projects.buildfile("riscv151")
    assert (projects.home / "riscv151" / "build" / "hammer_dag.py").is_file()


def test_runs_shows_the_whole_name_of_each_dag(monkeypatch, capsys) -> None:
    names = ["spring_asic_final_project.build-asap7.gcd", "spring_asic_final_project.build-sky130.long_name", "a"]
    monkeypatch.setattr(getpass, "getuser", lambda: "u")
    monkeypatch.setattr(sledgehammer_cli, "_airflow", lambda *a, **k: (
        0, "dag_id\n" + "".join(f"sledgehammer_{name}_u\n" for name in names) if a[1] == "list"
        else f"dag_id run_id state\n{a[2]} r1 success\n", ""))
    sledgehammer_cli._cmd_status([], list_only=True)
    rows = capsys.readouterr().out.splitlines()
    assert [row.split()[0] for row in rows] == names and len({row.index(" r1 ") for row in rows}) == 1


def test_a_project_shares_its_own_build(projects, monkeypatch) -> None:
    for build in ("riscv151/build", "spring/build", "e2e/build-asap7/gcd", "e2e/build-sky130/gcd"):
        projects.buildfile(*build.split("/", 1))
    projects.buildfile("spring/build-from-ann", **{"vlsi.core.airflow_dag_id": dag_id_for("build", "ann", "u")})

    def shared(project: str, design: str, obj_dir=None) -> str:
        monkeypatch.chdir(projects.home / project)
        dag = os.path.realpath(pd_store_cli._shared_dag_file(design, obj_dir))
        return os.path.relpath(dag, projects.home.resolve())

    assert shared("riscv151", "build") == "riscv151/build/hammer_dag.py"
    assert shared("spring", "build") == "spring/build/hammer_dag.py"
    assert shared("riscv151", "build_from_ann") == "spring/build-from-ann/build/hammer_dag.py"
    assert shared("e2e", "gcd", "build-sky130/gcd") == "e2e/build-sky130/gcd/hammer_dag.py"
    with pytest.raises(ShareError, match="called gcd: .*/e2e/build-asap7/gcd, .*/e2e/build-sky130/gcd. Pass --obj-dir"):
        shared("e2e", "gcd")
    (projects.home / "e2e" / "build-asap7").rename(projects.home / "e2e" / "put-aside")
    for name in ("top", "e2e.build-asap7.gcd"):
        with pytest.raises(ShareError, match=f"no DAG registered for {name}"):
            shared("e2e", name)


def _named_by_its_folder_only(projects) -> str:
    projects.buildfile("riscv151", **{"vlsi.core.airflow_dag_id": "sledgehammer_build_u"})
    assert set(projects.dags()) == {"sledgehammer_build_u"}
    return "sledgehammer_build_u"


def test_a_dag_that_gets_another_name_is_registered_under_that_one_only(projects) -> None:
    before = _named_by_its_folder_only(projects)
    assert projects.find("riscv151") == projects.find("riscv151", top="build") == before
    assert f"is called {RISCV} now; it was {before}." in projects.buildfile("riscv151")
    assert projects.dags() == {RISCV: "riscv151/build"}


def test_a_project_without_a_dag_never_runs_the_one_of_another(projects, monkeypatch) -> None:
    before = _named_by_its_folder_only(projects)
    (projects.home / "spring" / "build").mkdir(parents=True)
    for obj_dir, in_env in (("build", ""), ("build/", ""), (None, "build")):
        monkeypatch.setenv("OBJ_DIR", in_env)
        with pytest.raises(SystemExit, match=f"{before} is registered for .*/riscv151/build, not .*/spring/build"):
            projects.find("spring", obj_dir)


@pytest.mark.parametrize("build, before", [("build", "sledgehammer_build_u"), ("my top", "sledgehammer_my_top_u")])
def test_a_dag_that_is_named_after_its_folder_only_is_not_up_to_date(projects, build, before) -> None:
    def up_to_date(folder) -> bool:
        return sledgehammer_mode._has_dag(sledgehammer_mode.Build(str(folder), (), "", False))

    projects.buildfile("riscv151", build, **{"vlsi.core.airflow_dag_id": before})
    (projects.folder / "mine.py").symlink_to(projects.home / "riscv151" / build / "hammer_dag.py")
    projects.buildfile("", "build")
    folder, in_home, link = projects.home / "riscv151" / build, projects.home / "build", projects.home / "link"
    link.symlink_to(folder)
    for made in (folder, in_home):
        (made / "hammer.d").write_text(f"syn:\n\t$(HAMMER_EXEC) -p {made}/gone.yml --obj_dir {made} syn\n")
        os.utime(made / "hammer.d", (1, 1))
    assert not up_to_date(folder) and not up_to_date(link) and up_to_date(in_home)
    projects.buildfile("riscv151", build)
    assert up_to_date(folder) and up_to_date(link)


@pytest.fixture
def run(projects, monkeypatch):
    """run(<dag id>) is a run of that DAG, which holds the build folder of riscv151; its processes are in the set.
    Airflow's database has this record of it, or has none, or does not answer."""
    alive = set()
    monkeypatch.setattr(run_liveness, "local_run_processes", lambda dag_id, run_id, *_: alive & {(dag_id, run_id)})
    monkeypatch.setattr(run_liveness, "this_host", lambda: "here.example")

    def start(dag_id: str, record=None, **host) -> set:
        def fetch(*ids):
            assert ids == (dag_id, "r1")
            if record is None:
                raise run_liveness.DatabaseUnreachable("no server runs")
            return None if record == "none" else record

        monkeypatch.setattr(run_liveness, "fetch_run_activity", fetch)
        lock = projects.home / "riscv151" / "build" / run_liveness.RUN_LOCK_NAME
        lock.write_text(json.dumps({"dag_id": dag_id, "run_id": "r1", **host}))
        alive.add((dag_id, "r1"))
        return alive
    return start


@pytest.mark.parametrize("host", [{"host": "here.example"}, {}])
def test_a_dag_keeps_its_name_while_a_run_of_it_goes_on(projects, run, host) -> None:
    before = _named_by_its_folder_only(projects)
    alive = run(before, **host)
    for config in ({}, {"vlsi.core.airflow_dag_id": "sledgehammer_mine_u"}):
        said = projects.buildfile("riscv151", **config)
        assert f"NOTE: a run of {before} has not ended, so this DAG keeps that name." in said
        assert projects.dags() == {before: "riscv151/build"}
    alive.clear()  # The run was killed, so its lock is still there.
    assert "has not ended" not in projects.buildfile("riscv151")
    assert projects.dags() == {RISCV: "riscv151/build"}


@pytest.mark.parametrize("host", ["here.example", "other.example"])
@pytest.mark.parametrize("state, seconds_ago, goes_on", [
    ("running", 3, True), ("queued", 3, True), ("running", 3600, False), ("success", 3, False), ("failed", 3, False)])
def test_airflows_database_knows_whether_a_run_between_two_stages_goes_on(projects, run, host, state, seconds_ago,
                                                                          goes_on) -> None:
    before = _named_by_its_folder_only(projects)
    run(before, run_liveness.Activity(state, seconds_ago, []), host=host).clear()
    assert ("has not ended" in projects.buildfile("riscv151")) == goes_on
    assert projects.dags() == {before if goes_on else RISCV: "riscv151/build"}


@pytest.mark.parametrize("host, may_go_on", [("here.example", False), ("other.example", True)])
def test_a_run_that_airflows_database_does_not_know_can_only_go_on_at_another_host(projects, run, host,
                                                                                   may_go_on) -> None:
    before = _named_by_its_folder_only(projects)
    run(before, "none", host=host).clear()
    assert ("has not ended" in projects.buildfile("riscv151")) == may_go_on


@pytest.mark.parametrize("unseen", ["at another host", "without psutil"])
def test_a_dag_keeps_its_name_while_a_run_of_it_may_go_on(projects, run, monkeypatch, unseen) -> None:
    def without_psutil(*_, **__):
        raise ImportError("No module named 'psutil'")

    before = _named_by_its_folder_only(projects)
    if unseen == "at another host":
        run(before, host="other.example").clear()
    else:
        run(before)
        monkeypatch.setattr(run_liveness, "local_run_processes", without_psutil)
    assert "Make it again once the run has ended or is cancelled." in projects.buildfile("riscv151")
    assert projects.dags() == {before: "riscv151/build"}
    (projects.home / "riscv151" / "build" / run_liveness.RUN_LOCK_NAME).unlink()
    projects.buildfile("riscv151")
    assert projects.dags() == {RISCV: "riscv151/build"}


@pytest.mark.parametrize("whose", ["another build's", "another user's"])
def test_a_lock_does_not_keep_a_name_that_is_not_this_builds(projects, run, monkeypatch, whose) -> None:
    before = _named_by_its_folder_only(projects)
    run(before, host="other.example")
    if whose == "another build's":
        projects.buildfile("spring", **{"vlsi.core.airflow_dag_id": before})
    else:
        monkeypatch.setattr(run_liveness, "_other_owner", lambda lock: "ann")
    assert "has not ended" not in projects.buildfile("riscv151")
    assert projects.dags().pop(RISCV) == "riscv151/build"
    assert whose != "another build's" or projects.dags()[before] == "spring/build"


def test_a_run_on_another_hammer_counts_although_its_name_is_another_builds_now(projects, run, monkeypatch) -> None:
    before = _named_by_its_folder_only(projects)
    run(before)
    projects.buildfile("spring", **{"vlsi.core.airflow_dag_id": before})
    monkeypatch.setattr(sledgehammer_cli, "_other_python", lambda dag: "/other/python3")
    monkeypatch.setattr(sledgehammer_cli, "_made_with", lambda python: ("/other", None))
    with pytest.raises(SystemExit, match=f"a run of {before} has not ended, and it uses the Hammer in /other"):
        projects.buildfile("riscv151")
    assert projects.dags() == {before: "spring/build"}


@pytest.mark.parametrize("hammer", ["hammer", "copy/hammer"])
def test_a_copy_made_during_a_run_does_not_take_the_name_of_the_first(projects, run, monkeypatch, hammer) -> None:
    before = _named_by_its_folder_only(projects)
    run(before)
    (projects.home / "riscv151").rename(projects.home / "copy")
    projects.buildfile("riscv151", **{"vlsi.core.airflow_dag_id": before})
    dags = projects.home / hammer / "dags"
    monkeypatch.setenv("HAMMER_DAGS_FOLDER", str(dags))
    projects.buildfile("copy")
    assert projects.dags(dags)["sledgehammer_copy.build_u"] == "copy/build"
    assert projects.dags()[before] == "riscv151/build"


@pytest.mark.parametrize("other", ["another DAG", "a DAG that is gone", "a DAG that is gone, its name elsewhere"])
def test_the_run_of_another_dag_in_the_folder_does_not_matter(projects, run, other) -> None:
    before = _named_by_its_folder_only(projects)
    run(SPRING if other == "another DAG" else before)
    if other != "another DAG":
        (projects.home / "riscv151" / "build" / "hammer_dag.py").unlink()
    if other.endswith("elsewhere"):
        projects.buildfile("spring", **{"vlsi.core.airflow_dag_id": before})
    projects.buildfile("riscv151")
    projects.folder.joinpath(f"{before}.py").unlink(missing_ok=True)
    assert projects.dags() == {RISCV: "riscv151/build"}


def test_a_dag_that_another_checkout_named_anew_is_run_by_its_new_name(projects, monkeypatch) -> None:
    before = _named_by_its_folder_only(projects)
    monkeypatch.setenv("HAMMER_DAGS_FOLDER", str(projects.home / "riscv151" / "hammer" / "dags"))
    projects.buildfile("riscv151")
    assert [link.name for link in projects.folder.iterdir()] == [f"{before}.py"]
    assert projects.find("riscv151") == RISCV
    monkeypatch.setenv("HAMMER_DAGS_FOLDER", str(projects.folder))
    asked = []
    monkeypatch.setattr(sledgehammer_cli, "_airflow", lambda *a, **k: asked.append(a[2]) or (0, "", ""))
    sledgehammer_cli._cmd_status(["--design", "build"])
    monkeypatch.chdir(projects.home / "hammer")
    sledgehammer_cli._cmd_status(["--design", "build"])
    monkeypatch.chdir(projects.home / "riscv151")
    monkeypatch.setenv("HAMMER_DAGS_FOLDER", str(projects.home / "spring" / "hammer" / "dags"))
    sledgehammer_cli._cmd_status(["--design", "build"])
    assert asked == [RISCV] * 3


def test_a_build_that_two_mounts_lead_to_is_registered_once(projects) -> None:
    projects.buildfile("disk/spring")
    dag = projects.home / "net" / "spring" / "build" / "hammer_dag.py"
    dag.parent.mkdir(parents=True)
    os.link(projects.home / "disk" / "spring" / "build" / "hammer_dag.py", dag)  # one file with two real paths
    projects.buildfile("net/spring")
    assert projects.dags() == {"sledgehammer_net.spring.build_u": "net/spring/build"}


def test_a_name_from_the_config_is_used_as_it_is(projects) -> None:
    projects.buildfile("riscv151", **{"vlsi.core.airflow_dag_id": "sledgehammer_chip_u"})
    assert projects.dags() == {"sledgehammer_chip_u": "riscv151/build"}
    assert projects.find("", top="chip") == projects.find("", top="riscv151/build") == "sledgehammer_chip_u"
    said = projects.buildfile("spring", **{"vlsi.core.airflow_dag_id": "sledgehammer_chip_u"})
    assert re.search(r"now builds .*/spring/build instead of .*/riscv151/build, which has that DAG id too", said)
    assert projects.dags() == {"sledgehammer_chip_u": "spring/build"}


def test_the_time_saved_is_shown_with_the_whole_name_of_each_dag() -> None:
    names = [f"sledgehammer_spring_asic_final_project.build-{pdk}.gcd_u" for pdk in ("asap7", "sky130")]
    events = [{"event": "hit", "stage": "syn", "dag_id": name, "run_id": "r1", "ts": 1.0} for name in names]
    rows = time_tracking.format_savings_report(events, group_by="dag").splitlines()
    assert sorted(row.split()[0] for row in rows if row.startswith("sledgehammer_")) == names
    assert len({len(row) for row in rows if row.startswith(("sledgehammer_", "dag ", "---"))}) == 1
