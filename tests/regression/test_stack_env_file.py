import os
import shutil
import subprocess
import sys

import pytest

from hammer.shell import pd_store_cli, sledgehammer_cli, sledgehammer_postgres
from tests.utils import fake_postgres, venv_sh

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None, reason="needs bash")

_CONN = "AIRFLOW__DATABASE__SQL_ALCHEMY_CONN"


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    """Point SLEDGE_ENV_FILE at a file exporting the given variables; restores them afterwards."""
    def write(**exports) -> None:
        for name in (_CONN, "HAMMER_PG_HOST", *exports):
            # setenv first so monkeypatch records an undo even for an unset variable
            monkeypatch.setenv(name, "x")
            monkeypatch.delenv(name)
        f = tmp_path / "env.sh"
        f.write_text("".join(f"export {k}='{v}'\n" for k, v in exports.items()))
        monkeypatch.setenv("SLEDGE_ENV_FILE", str(f))
    return write


@pytest.fixture
def passthrough(tmp_path, monkeypatch):
    """main() for `sledgehammer dags list`; returns the env airflow would be exec'd with."""
    secrets = tmp_path / "secrets.gpg"
    secrets.write_text("")
    monkeypatch.setenv("SLEDGE_SECRETS_FILE", str(secrets))
    monkeypatch.delenv("SLEDGE_DRYRUN", raising=False)
    monkeypatch.setenv("AIRFLOW_HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    real_run = subprocess.run

    def run(cmd, *a, **k):
        assert cmd[0] != "gpg", "decrypted the GPG secrets"
        return real_run(cmd, *a, **k)

    def execve(path, argv, env):
        raise SystemExit(env)

    monkeypatch.setattr(sledgehammer_cli.subprocess, "run", run)
    monkeypatch.setattr(sledgehammer_cli.os, "execve", execve)

    def go() -> dict:
        monkeypatch.setattr(sys, "argv", ["sledgehammer", "dags", "list"])
        with pytest.raises(SystemExit) as cm:
            sledgehammer_cli.main()
        return cm.value.code

    return go


def test_passthrough_reads_stack_env(env_file, passthrough, tmp_path, monkeypatch, capsys) -> None:
    env_file(**{_CONN: "postgresql://stack/db", "HAMMER_PG_HOST": "stackhost", "AIRFLOW_HOME": "/stack"})
    monkeypatch.setenv("AIRFLOW_HOME", str(tmp_path))
    env = passthrough()
    assert env[_CONN] == "postgresql://stack/db"
    assert env["HAMMER_PG_HOST"] == "stackhost"
    assert env["AIRFLOW_HOME"] == sledgehammer_cli.REPO
    assert "stack env from" in capsys.readouterr().err


def test_passthrough_export_beats_env_file(env_file, passthrough, monkeypatch) -> None:
    env_file(**{_CONN: "postgresql://stack/db"})
    monkeypatch.setenv(_CONN, "postgresql://mine/db")
    assert passthrough()[_CONN] == "postgresql://mine/db"


@pytest.mark.parametrize("home, database, taken", [("repo", "", "/stack"), ("repo", "postgresql://mine/db", "repo"),
                                                   ("/mine", "", "/mine")])
def test_airflow_home_counts_as_yours_unless_only_venv_sh_set_it(env_file, monkeypatch, home, database, taken) -> None:
    env_file(AIRFLOW_HOME="/stack", HAMMER_PD_CACHE="1")
    monkeypatch.setenv("AIRFLOW_HOME", home.replace("repo", sledgehammer_cli.REPO))
    if database:
        monkeypatch.setenv(_CONN, database)
    assert sledgehammer_cli._load_stack_env()
    assert os.environ["AIRFLOW_HOME"] == taken.replace("repo", sledgehammer_cli.REPO)


@pytest.fixture
def source_venv_sh(tmp_path, monkeypatch):
    """Make this process a terminal where venv.sh loaded these secrets."""
    def source(**secrets) -> None:
        checkout = venv_sh.checkout(tmp_path / "checkout", secrets="".join(f"{k}={v}\n" for k, v in secrets.items()))
        fake_postgres.executable(tmp_path / "bin" / "gpg", venv_sh.GPG)
        monkeypatch.setenv("PATH", os.pathsep.join([str(tmp_path / "bin"), os.environ["PATH"]]))
        monkeypatch.setattr(sledgehammer_cli, "REPO", str(checkout))
        venv_sh.source(checkout, monkeypatch)
        assert os.environ[_CONN] == secrets[_CONN]
    return source


@pytest.mark.parametrize("theirs, since, used", [
    ("postgresql://stack/db", None, False), ("postgresql://sourced/db", None, True), ("", None, True),
    ("postgresql+psycopg2://sourced:5432/db", None, True), ("unset", None, True),
    ("postgresql://stack/db", "postgresql://mine/db", True)
], ids=["another", "the-same", "none", "the-same-in-other-words", "unset", "you-set-your-own"])
def test_a_file_for_another_database_than_the_one_venv_sh_loaded_is_left_out(env_file, source_venv_sh, monkeypatch,
                                                                             capsys, theirs, since, used) -> None:
    env_file(HAMMER_PD_CACHE="1", **({_CONN: theirs} if theirs not in ("", "unset") else {}))
    if theirs == "unset":
        with open(os.environ["SLEDGE_ENV_FILE"], "a") as f:
            f.write(f"unset {_CONN}\n")
    source_venv_sh(**{_CONN: "postgresql://sourced/db"})
    if since:
        monkeypatch.setenv(_CONN, since)
    assert bool(sledgehammer_cli._load_stack_env()) == used == ("HAMMER_PD_CACHE" in os.environ)
    assert os.environ[_CONN] == (since or "postgresql://sourced/db")
    assert ("source it after venv.sh" in capsys.readouterr().err) != used


@pytest.mark.parametrize("b, same", [
    ("postgresql+psycopg2://me:my%20pw@LOCALHOST:5432/db?sslmode=prefer", True), ("postgresql://127.0.0.1/db", True),
    ("postgresql://localhost/db2", False), ("postgresql://localhost:5433/db", False), ("postgresql://other/db", False),
    ("sqlite:////airflow.db", False)])
def test_two_connections_are_compared_by_where_they_lead(b, same) -> None:
    a = "postgresql://localhost/db"
    assert sledgehammer_postgres.same_database(a, b) == sledgehammer_postgres.same_database(b, a) == same
    assert sledgehammer_postgres.same_database(b, b) and not sledgehammer_postgres.same_database("sqlite:////b.db", b)


@pytest.mark.parametrize("password, used", [("sourcedpw", "cachepw"), ("mine", "mine")], ids=["loaded", "set-since"])
def test_a_file_with_only_a_cache_brings_its_password_too(env_file, source_venv_sh, monkeypatch, password,
                                                          used) -> None:
    env_file(HAMMER_PG_HOST="cachehost", HAMMER_PG_PASSWORD="cachepw")
    source_venv_sh(**{_CONN: "postgresql://sourced/db", "HAMMER_PG_PASSWORD": "sourcedpw"})
    monkeypatch.setenv("HAMMER_PG_PASSWORD", password)
    assert sledgehammer_cli._load_stack_env()
    assert os.environ["HAMMER_PG_HOST"] == "cachehost" and os.environ[_CONN] == "postgresql://sourced/db"
    assert os.environ["HAMMER_PG_PASSWORD"] == used


def test_studio_reads_stack_env(env_file, tmp_path, capsys) -> None:
    env_file(HAMMER_PG_HOST="fromfile")
    master = tmp_path / "master.json"
    master.write_text("{}")
    assert pd_store_cli.main(["stage-key", "synthesis", "--master", str(master)]) == 0
    out, err = capsys.readouterr()
    assert len(out.split()) == 1
    assert "stack env from" in err
    assert os.environ["HAMMER_PG_HOST"] == "fromfile"


def test_a_path_with_shell_syntax_is_sourced_not_run(tmp_path, monkeypatch, env_file) -> None:
    env_file(SLEDGE_STACK_PROBE="loaded")
    monkeypatch.chdir(tmp_path)
    canary = tmp_path / "INJECTED"
    weird = tmp_path / 'a"$(touch INJECTED)"b'
    weird.mkdir()
    target = weird / "env.sh"
    target.write_text("export SLEDGE_STACK_PROBE='loaded'\n")
    monkeypatch.setenv("SLEDGE_ENV_FILE", str(target))
    assert sledgehammer_cli._load_stack_env() == str(target)
    assert os.environ.get("SLEDGE_STACK_PROBE") == "loaded"
    assert not canary.exists()
