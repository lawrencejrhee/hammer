import getpass
import json
import os
import re
import shutil
import subprocess
import sys
from types import SimpleNamespace

import pytest

from hammer.shell import sledgehammer_cli
from hammer.vlsi import hammer_build_systems, run_liveness
from tests.utils import fake_postgres
from tests.utils.mode_project import MAKEFILE, Project, settle

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX executables")


MINE = f'HAMMER_PY = "{sys.executable}"'


def _make(p, python, obj_dir):
    """Make this build's DAG, as if with that Python; returns the DAG."""
    p.type(f"make buildfile OBJ_DIR={obj_dir}")
    settle(obj_dir)
    dag = obj_dir / "hammer_dag.py"
    st = dag.stat()
    assert MINE in dag.read_text()
    dag.write_text(dag.read_text().replace(MINE, f'HAMMER_PY = "{python}"'))
    os.utime(dag, ns=(st.st_atime_ns, st.st_mtime_ns))
    return dag


@pytest.fixture
def made_by(tmp_path):
    """A project whose DAG was made by the given Python, and that DAG."""
    def make(python):
        p = Project(tmp_path / "vlsi", "sledgehammer")
        return p, _make(p, python, p.obj)
    return make


def _python(path, hammer=fake_postgres.REPO, driver=True):
    """A Python that greets, has the Hammer in that folder, if any, and psycopg2 or not."""
    says = f"echo '@{hammer}/hammer/vlsi/__init__.py'\n" if hammer else ""
    return fake_postgres.executable(path, f"#!/bin/sh\necho Welcome\n{says}exit {0 if driver and hammer else 1}\n")


def _set_up(folder):
    """The files of another Hammer that say it can be sourced and has the cancel command."""
    for name in ("venv.sh", ".venv/bin/activate", "hammer/shell/sledgehammer_cancel.py"):
        fake_postgres.executable(folder / name, "")
    return folder


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
@pytest.mark.parametrize("has", ["no Python", "a Python that does not start", "no driver", "no Hammer",
                                 "another Hammer"])
def test_sledgehammer_buildfile_makes_the_dag_again_on_its_own_python(tmp_path, made_by, has) -> None:
    python, other = tmp_path / "env" / "bin" / "python3", tmp_path / "other hammer"
    if has != "no Python":
        _python(python, {"no Hammer": None, "another Hammer": other}.get(has, fake_postgres.REPO), has != "no driver")
    if has == "a Python that does not start":
        python.chmod(0o644)
    p, dag = made_by(python)
    assert "next: sledgehammer buildfile" in p.type("mode set sledgehammer")
    said = p.type("sledgehammer buildfile")
    assert "registered sledgehammer_top_" in said and "The Makefile here" not in said
    assert (f"NOTE: this build's DAG was made by the Hammer in {other} before.\n"
            f"  To go back to that one later, delete {p.obj}/hammer.d first.\n" in said) == (has == "another Hammer")
    assert MINE in dag.read_text()
    assert "next: sledgehammer syn" in p.type("mode set sledgehammer")


def _dag_id(dag):
    return f"sledgehammer_{dag.parent.name}_{getpass.getuser()}"


def _start_a_run(dag):
    # No database can be asked here, so whether this run, on another computer, has ended is not known.
    (dag.parent / run_liveness.RUN_LOCK_NAME).write_text(json.dumps(
        {"run_id": "cli_1", "dag_id": _dag_id(dag), "host": "far.away", "user": "x"}))


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
@pytest.mark.parametrize("line", ["sledgehammer buildfile", "touch design.yml; sledgehammer buildfile",
                                  "touch design.yml; make buildfile"])
@pytest.mark.parametrize("hammer, held", [("another", True), ("another", False), ("this", True)])
def test_while_a_run_of_another_hammer_works_its_dag_stays(tmp_path, made_by, hammer, held, line) -> None:
    other = _set_up(tmp_path / "other hammer")
    p, dag = made_by(_python(tmp_path / "env" / "bin" / "python3",
                             other if hammer == "another" else fake_postgres.REPO, hammer == "another"))
    if held:
        _start_a_run(dag)
    before, listed = dag.read_text(), (p.obj / "hammer.d").read_text()
    said = p.type(f"{line} || echo failed")
    if hammer == "another" and held:
        assert f"a run of {_dag_id(dag)} on far.away may not have ended, and it uses the Hammer in {other}.\n" in said
        assert f"by typing in a new terminal on far.away:\n    source '{other}/venv.sh'\n" \
               f"    sledgehammer cancel cli_1 --obj_dir {p.obj}\n" in said
        assert "failed\n" in said and "registered" not in said and "NOTE: this build's DAG" not in said
        assert dag.read_text() == before and (p.obj / "hammer.d").read_text() == listed
        remove = re.search(r"any more, remove its lock and then build again:\n    (rm .*)\n", said)
        assert remove and "NOTE: this build's DAG" in p.type(f"{remove[1]}; {line}") and MINE in dag.read_text()
    else:
        assert "failed\n" not in said and MINE in dag.read_text()


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
@pytest.mark.parametrize("here", [False, True])
def test_it_stays_too_when_its_python_works_on_the_other_computer_only(tmp_path, made_by, here) -> None:
    python = tmp_path / "scratch" / "bin" / "python3"
    if here:
        fake_postgres.executable(python, "\x7fELF for another processor")
    p, dag = made_by(python)
    _start_a_run(dag)
    before = dag.read_text()
    said = p.type("sledgehammer buildfile || echo failed")
    assert f"it uses {python}, which this computer cannot start.\n" in said and "failed\n" in said
    assert f"or stop it by typing on far.away:\n    sledgehammer cancel cli_1 --obj_dir {p.obj}\n" in said
    assert dag.read_text() == before


LIVE, OVER = (run_liveness.Activity(state, 3, []) for state in ("running", "success"))
OLD = run_liveness.Activity("running", 3600, [run_liveness.Task("syn", "running", "far.away", 1, "t", 3600)])
UNKNOWN = "not in the database"
NO_DATABASE = None


@pytest.fixture
def take_over(tmp_path, monkeypatch, capsys):
    """What making a build's DAG again says while a run of it on another Hammer holds the folder."""
    monkeypatch.setattr(run_liveness, "this_host", lambda: "here")
    obj_dir = tmp_path / "build"
    obj_dir.mkdir()

    def make(record, host="here", processes=(), owner=None, dag_id=f"sledgehammer_build_{getpass.getuser()}",
             folder=obj_dir, of=None):
        def fetch(*_):
            if record is NO_DATABASE:
                raise run_liveness.DatabaseUnreachable("no server runs")
            return None if record is UNKNOWN else record

        def list_processes(*_):
            if processes == "no psutil":
                raise ImportError("No module named 'psutil'")
            return list(processes)

        monkeypatch.setattr(run_liveness, "fetch_run_activity", fetch)
        monkeypatch.setattr(run_liveness, "local_run_processes", list_processes)
        monkeypatch.setattr(run_liveness, "_other_owner", lambda lock: owner)
        python = _python(tmp_path / "env" / "bin" / "python3", _set_up(tmp_path / "other"))
        (obj_dir / "hammer_dag.py").write_text(
            f'HAMMER_PY = "{python}"\nOBJ_DIR = "{obj_dir}"\nwith DAG(\n    dag_id=\'{dag_id}\',\n')
        (obj_dir / run_liveness.RUN_LOCK_NAME).write_text(
            json.dumps({"run_id": "cli_1", "dag_id": of or dag_id, "host": host}))
        try:
            hammer_build_systems._take_over_from_another_hammer(SimpleNamespace(obj_dir=str(folder)))
        except SystemExit as e:
            return str(e).replace(str(tmp_path), "")
        return capsys.readouterr().out.replace(str(tmp_path), "")
    return make


TAKEN_OVER = "NOTE: this build's DAG was made by the Hammer in /other before."
CANCEL = "    sledgehammer cancel cli_1 --obj_dir /build"
CANCEL_THERE = f"    source /other/venv.sh\n{CANCEL}"
REMOVE = ("  If nothing of it runs any more, remove its lock and then build again:\n"
          "    rm /build/.sledgehammer-run.lock")


@pytest.mark.parametrize("record, host, processes, known, stop", [
    (LIVE, "here", [], "has not", f":\n{CANCEL}"),
    (LIVE, "far.away", [], "has not", f":\n{CANCEL}"),
    (OLD, "far.away", [], "on far.away may not have", f":\n{CANCEL}\n{REMOVE}"),
    (UNKNOWN, "here", ["a stage"], "has not", f" in a new terminal:\n{CANCEL_THERE}"),
    (NO_DATABASE, "here", ["a stage"], "has not", f" in a new terminal:\n{CANCEL_THERE}"),
    (NO_DATABASE, "here", "no psutil", "may not have", f" in a new terminal:\n{CANCEL_THERE}\n{REMOVE}"),
    (UNKNOWN, "far.away", [], "on far.away may not have",
     f" in a new terminal on far.away:\n{CANCEL_THERE}\n{REMOVE}"),
    (NO_DATABASE, "far.away", [], "on far.away may not have",
     f" in a new terminal on far.away:\n{CANCEL_THERE}\n{REMOVE}")])
def test_it_says_what_is_known_of_that_run_and_how_to_end_it(take_over, record, host, processes, known, stop) -> None:
    assert take_over(record, host, processes) == (
        f"[sledgehammer] a run of sledgehammer_build_{getpass.getuser()} {known} ended, "
        "and it uses the Hammer in /other.\n"
        "  The DAG is not made again now, as the rest of that run would then use this Hammer.\n"
        f"  Wait until it has ended, or stop it by typing{stop}")


@pytest.mark.parametrize("record, host, owner", [(OVER, "here", None), (OVER, "far.away", None), (OVER, "here", "ann"),
                                                 (UNKNOWN, "here", None), (NO_DATABASE, "here", None)])
def test_a_run_that_is_over_does_not_keep_the_dag(take_over, record, host, owner) -> None:
    assert take_over(record, host, owner=owner).startswith(TAKEN_OVER)


@pytest.mark.parametrize("record, sure", [(LIVE, True), (OLD, False), (UNKNOWN, False), (NO_DATABASE, False)])
def test_a_run_of_another_user_is_theirs_to_stop(take_over, record, sure) -> None:
    said = take_over(record, owner="ann")
    assert ("has not ended" if sure else "may not have ended") in said and "cancel" not in said
    assert said.endswith("  Wait until it has ended. Only ann can stop it." + ("" if sure else f"\n{REMOVE}"))


def test_a_run_of_a_dag_that_cancel_does_not_find_is_stopped_in_airflow(take_over) -> None:
    assert take_over(LIVE, dag_id="chip").endswith("  Wait until it has ended, or stop it in Airflow.")


@pytest.mark.parametrize("missing", ["venv.sh", ".venv/bin/activate", "hammer/shell/sledgehammer_cancel.py"])
def test_a_hammer_that_cannot_be_sourced_or_has_no_cancel_is_not_named_for_it(take_over, tmp_path, monkeypatch,
                                                                              missing) -> None:
    has = os.path.isfile
    monkeypatch.setattr(os.path, "isfile", lambda path: has(path) and path != f"{tmp_path}/other/{missing}")
    assert take_over(NO_DATABASE, "far.away").endswith(f"or stop it by typing on far.away:\n{CANCEL}\n{REMOVE}")


def test_a_run_of_another_dag_in_that_folder_does_not_keep_this_one(take_over) -> None:
    assert take_over(LIVE, of="sledgehammer_before_u").startswith(TAKEN_OVER)


def test_a_run_counts_although_the_dag_of_its_name_is_another_builds_here(take_over, tmp_path, monkeypatch) -> None:
    dag_id, other = f"sledgehammer_build_{getpass.getuser()}", tmp_path / "other_build.py"
    other.write_text(f"with DAG(\n    dag_id='{dag_id}',\n")
    (tmp_path / "dags").mkdir()
    (tmp_path / "dags" / f"{dag_id}.py").symlink_to(other)
    monkeypatch.setenv("AIRFLOW__CORE__DAGS_FOLDER", str(tmp_path / "dags"))
    assert "has not ended" in take_over(LIVE)


def test_a_build_folder_is_the_same_one_through_a_second_mount(take_over, tmp_path, monkeypatch) -> None:
    (tmp_path / "mount").symlink_to(tmp_path)
    monkeypatch.setattr(os.path, "realpath", str)  # The path of a mount, unlike that of a link, leads nowhere else.
    assert "has not ended" in take_over(LIVE, folder=tmp_path / "mount" / "build")


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
@pytest.mark.parametrize("given", [None, "/my/file"])
def test_buildfile_says_where_the_connection_to_airflows_database_is(tmp_path, monkeypatch, given) -> None:
    (tmp_path / "Makefile").write_text("buildfile:\n\techo $$SLEDGE_METADATA_CONN_FILE > said\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sledgehammer_cli, "REPO", "/the/checkout")
    if given:
        monkeypatch.setenv("SLEDGE_METADATA_CONN_FILE", given)
    else:
        monkeypatch.delenv("SLEDGE_METADATA_CONN_FILE", raising=False)
    assert sledgehammer_cli._cmd_buildfile([]) == 0
    assert (tmp_path / "said").read_text().strip() == (given or "/the/checkout/.sledgehammer/.sledge_metadata_conn")


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
def test_a_run_in_one_build_keeps_no_other_build_from_being_made(tmp_path) -> None:
    other = tmp_path / "other"
    python = _python(tmp_path / "env" / "bin" / "python3", other)
    # make reads no hammer.d here, so it does not say which of the two builds this is about.
    makefile = MAKEFILE.replace("build/top", "build/$(TOP)").replace("-include", "#")
    p = Project(tmp_path / "vlsi", "sledgehammer", makefile)
    a, b = (_make(p, python, p.root / "build" / name) for name in ("a", "b"))
    _start_a_run(b)
    before = b.read_text()
    said = p.type("sledgehammer buildfile TOP=a")
    assert "registered sledgehammer_a_" in said and MINE in a.read_text()
    assert f"delete {a.parent}/hammer.d first" in said and "build/b" not in said and "cli_1" not in said
    assert "cli_1" in p.type("sledgehammer buildfile TOP=b || true") and b.read_text() == before


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
def test_a_copy_of_that_project_gets_its_own_dag_meanwhile(tmp_path, made_by) -> None:
    p, dag = made_by(_python(tmp_path / "env" / "bin" / "python3", tmp_path / "other"))
    _start_a_run(dag)
    p.type(f"cp -a {p.root} {tmp_path}/copy")
    before = dag.read_text()
    said = p.type("sledgehammer buildfile", cwd=tmp_path / "copy")
    assert "registered sledgehammer_top_" in said and "made by the Hammer" not in said
    assert dag.read_text() == before


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
@pytest.mark.parametrize("hammer", ["another", "this one without the driver"])
def test_a_makefile_that_starts_another_python_itself_is_named(tmp_path, made_by, hammer) -> None:
    p, dag = made_by(_python(tmp_path / "env" / "bin" / "python3",
                             tmp_path / "other" if hammer == "another" else fake_postgres.REPO, hammer == "another"))
    (p.root / "Makefile").write_text((p.root / "Makefile").read_text().replace(
        " build\n-include", f" build\n\tsed -i 's|^HAMMER_PY = .*|HAMMER_PY = \"{tmp_path}/env/bin/python3\"|' "
        "$(OBJ_DIR)/hammer_dag.py\n-include"))
    said = p.type("sledgehammer buildfile")
    what = f"the Hammer in {tmp_path}/other itself" if hammer == "another" \
        else f"{tmp_path}/env/bin/python3 itself, which has no psycopg2 and so no cache"
    assert f"The Makefile here starts {what}, so the stages run on that one." in said


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
def test_a_dag_on_another_python_that_has_this_hammer_and_the_driver_stays_there(tmp_path, made_by) -> None:
    p, dag = made_by(_python(tmp_path / "env" / "bin" / "python3"))
    before = dag.read_text()
    assert "next: sledgehammer syn" in p.type("mode set sledgehammer")
    p.type("sledgehammer buildfile")
    assert dag.read_text() == before


@pytest.fixture
def said(tmp_path, monkeypatch, capsys):
    """What `sledgehammer syn` says before it triggers a run of a DAG that the given Python made."""
    def run(python):
        dags, obj_dir = tmp_path / "dags", tmp_path / "build" / "top"
        dags.mkdir()
        obj_dir.mkdir(parents=True)
        dag = dags / f"sledgehammer_top_{getpass.getuser()}.py"
        dag.write_text(f'HAMMER_PY = "{python}"\nOBJ_DIR = "{obj_dir}"\n')
        monkeypatch.setattr(sledgehammer_cli, "_dags_folder", lambda: (str(dags), "test"))
        monkeypatch.setattr(sledgehammer_cli, "_airflow", lambda *args, capture=True: (1, "", ""))
        with pytest.raises(SystemExit, match="trigger failed"):
            sledgehammer_cli._cmd_run(["syn", "-t", "top"])
        return capsys.readouterr().out
    return run


@pytest.mark.parametrize("has, problem", [("no driver", "which has no psycopg2 and so no cache"),
                                          ("no Hammer", "which has no Hammer"),
                                          ("no Python", "which this computer cannot start")])
def test_a_run_whose_stages_fail_or_get_no_cache_says_what_to_type(said, tmp_path, has, problem) -> None:
    python = tmp_path / "env" / "bin" / "python3"
    if has != "no Python":
        _python(python, None if has == "no Hammer" else fake_postgres.REPO, driver=False)
    out = said(python)
    assert re.search(rf"top's DAG was made by {re.escape(str(python))}, {problem}\.\n.*type sledgehammer buildfile",
                     out)


@pytest.mark.parametrize("folder", ["other/.venv/bin", "env/bin"])
def test_a_run_on_another_hammer_says_so_wherever_its_python_lies(said, tmp_path, folder) -> None:
    out = said(_python(tmp_path / folder / "python3", tmp_path / "other"))
    assert f"top's DAG was made by the Hammer in {tmp_path}/other, so its stages run on that one." in out
    assert "type sledgehammer buildfile" in out


def test_another_python_that_has_this_hammer_and_the_driver_is_fine(said, tmp_path) -> None:
    out = said(_python(tmp_path / "env" / "bin" / "python3"))
    assert "made by" not in out


def test_a_python_that_never_answers_is_not_waited_for(said, tmp_path, monkeypatch) -> None:
    run = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda *args, timeout, **kwargs: run(*args, timeout=timeout / 60, **kwargs))
    python = fake_postgres.executable(tmp_path / "env" / "bin" / "python3", "#!/bin/sh\nexec sleep 30\n")
    assert "which this computer cannot start" in said(python)


def test_a_python_is_asked_which_hammer_it_has_wherever_you_are(tmp_path, monkeypatch) -> None:
    (tmp_path / "hammer" / "vlsi").mkdir(parents=True)
    for package in ("hammer", "hammer/vlsi"):
        (tmp_path / package / "__init__.py").touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PYTHONPATH", str(fake_postgres.REPO))
    assert sledgehammer_cli._made_with(sys.executable)[0] is None
    monkeypatch.setattr(sledgehammer_cli, "REPO", str(tmp_path))
    assert sledgehammer_cli._made_with(sys.executable)[0] == str(fake_postgres.REPO)


@pytest.mark.parametrize("name", ["python", "python3", "python3.11"])
def test_a_dag_that_this_python_made_is_fine_under_any_of_its_names(said, name) -> None:
    assert "made by" not in said(os.path.join(os.path.dirname(sys.executable), name))
