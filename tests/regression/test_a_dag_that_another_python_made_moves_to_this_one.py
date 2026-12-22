import getpass
import os
import re
import shutil
import sys

import pytest

from hammer.shell import sledgehammer_cli
from tests.utils import fake_postgres
from tests.utils.mode_project import Project, settle

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX executables")


MINE = f'HAMMER_PY = "{sys.executable}"'


@pytest.fixture
def made_by(tmp_path):
    """A project whose DAG was made by the given Python, and that DAG."""
    def make(python):
        p = Project(tmp_path / "vlsi", "sledgehammer")
        p.type("make buildfile")
        settle(p.obj)
        dag = p.obj / "hammer_dag.py"
        st = dag.stat()
        assert MINE in dag.read_text()
        dag.write_text(dag.read_text().replace(MINE, f'HAMMER_PY = "{python}"'))
        os.utime(dag, ns=(st.st_atime_ns, st.st_mtime_ns))
        return p, dag
    return make


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
@pytest.mark.parametrize("driver", ["no Python", "no driver"])
def test_sledgehammer_buildfile_makes_the_dag_again_on_its_own_python(tmp_path, made_by, driver) -> None:
    python = tmp_path / "env" / "bin" / "python3"
    if driver == "no driver":
        fake_postgres.executable(python, "#!/bin/sh\nexit 1\n")
    p, dag = made_by(python)
    assert "next: sledgehammer buildfile" in p.type("mode set sledgehammer")
    assert "registered sledgehammer_top_" in p.type("sledgehammer buildfile")
    assert MINE in dag.read_text()
    assert "next: sledgehammer syn" in p.type("mode set sledgehammer")


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
def test_a_dag_on_another_python_that_has_the_driver_stays_there(tmp_path, made_by) -> None:
    p, dag = made_by(fake_postgres.executable(tmp_path / "env" / "bin" / "python3", "#!/bin/sh\n"))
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


@pytest.mark.parametrize("works, problem", [(True, "which has no psycopg2 and so no cache"), (False, "which is gone")],
                         ids=["no-driver", "removed"])
def test_a_run_whose_stages_get_no_cache_says_how_they_would(said, tmp_path, works, problem) -> None:
    python = tmp_path / "env" / "bin" / "python3"
    if works:
        fake_postgres.executable(python, "#!/bin/sh\nexit 1\n")
    out = said(python)
    assert re.search(rf"top's DAG was made by {re.escape(str(python))}, {problem}", out)
    assert "type sledgehammer buildfile" in out and ("run sledgehammer setup in that environment" in out) == works


def test_another_python_that_has_the_driver_is_fine(said, tmp_path) -> None:
    out = said(fake_postgres.executable(tmp_path / "env" / "bin" / "python3", "#!/bin/sh\n"))
    assert "made by" not in out


@pytest.mark.parametrize("name", ["python", "python3", "python3.11"])
def test_a_dag_that_this_python_made_is_fine_under_any_of_its_names(said, name) -> None:
    assert "made by" not in said(os.path.join(os.path.dirname(sys.executable), name))
