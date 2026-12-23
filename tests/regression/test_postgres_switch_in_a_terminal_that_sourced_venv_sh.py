import json
import os
import shutil
import subprocess
import sys

import pytest

from hammer.shell import pd_store_cli, sledgehammer_cli
from tests.utils import fake_postgres, venv_sh
from tests.utils.postgres_switch import CONN, OLD_CONN, PASSPHRASE, SECRETS, Sandbox, row

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None, reason="needs bash")


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    return fake_postgres.system_tools(tmp_path_factory.mktemp("tools"))


@pytest.fixture
def box(tmp_path, monkeypatch, capsys, tools):
    """An account in a terminal where venv.sh loaded the secrets."""
    sandbox = Sandbox(tmp_path, monkeypatch, capsys, tools)
    venv_sh.source(venv_sh.checkout(sandbox.repo), monkeypatch)
    assert os.environ[CONN] == OLD_CONN
    yield sandbox
    sandbox.restore()


def typed(monkeypatch, line: str) -> str:
    """What this command line ends with: the message it exits with or the program that it hands over to."""
    environ = dict(os.environ)
    monkeypatch.setattr(sys, "argv", line.split())
    try:
        return str(pd_store_cli.main() if line.startswith("studio") else sledgehammer_cli.main())
    except (SystemExit, AssertionError) as end:
        return str(end)
    finally:
        os.environ.clear()
        os.environ.update(environ)


def stop(checkout) -> str:
    return f"Load those first, with: source {checkout}/venv.sh"


def unload(monkeypatch) -> None:
    for name in (CONN, "SLEDGE_SECRETS_SUM", "SLEDGE_SECRETS_FROM", "SLEDGE_SECRETS_FOR", "SLEDGE_SECRETS_LOADED"):
        monkeypatch.delenv(name)


def test_a_switch_does_not_call_the_loaded_secrets_settings_of_your_own(box) -> None:
    rc, out, err = box.run("use", "local", answers=[PASSPHRASE, "y", "local"])
    assert rc == 0, out + err
    assert "  cache    alice@barney.example.edu:5544/sledgehammer_studio\n" \
           f"       ->  alice@localhost:{box.port}/sledgehammer_studio\n" in out
    assert "keeps winning" not in out
    assert f"Type this again in every open terminal, this one too:\n    source {box.repo}/venv.sh\n" in out


@pytest.mark.parametrize("command", [("show",), ("cache",), ("configure",), ("use", "local")])
@pytest.mark.parametrize("file_is", ["changed", "gone"])
def test_with_secrets_that_have_changed_since_it_asks_to_source_first(box, command, file_is) -> None:
    before = box.secrets.read_text()
    if file_is == "gone":
        box.secrets.unlink()
    else:
        box.secrets.write_text(before + "MORE=1\n")
    why, out, _ = box.run(*command)
    assert f"Load those first, with: source {box.repo}/venv.sh" in why and not out
    assert not box.target.exists() and (file_is == "gone" or box.secrets.read_text() == before + "MORE=1\n")


@pytest.mark.parametrize("changed, database, stops", [
    (True, None, True), (True, "postgresql://mine/db", False), (True, "", True), (False, None, False)],
    ids=["changed", "changed-but-you-named-another-database", "changed-and-none-is-named", "the-same"])
@pytest.mark.parametrize("line", ["sledgehammer dags list", "sledgehammer syn -t top", "sledgehammer mode",
                                  "sledgehammer buildfile", "studio stage-key synthesis --master master.json"])
def test_so_does_each_command_that_would_use_the_old_database(box, monkeypatch, line, changed, database,
                                                              stops) -> None:
    (box.tmp / "master.json").write_text("{}")
    if changed:
        box.secrets.write_text(SECRETS + "MORE=1\n")
    if database is not None:
        monkeypatch.setenv(CONN, database)
    assert (stop(box.repo) in typed(monkeypatch, line)) == stops
    if stops:
        venv_sh.source(box.repo, monkeypatch)
        assert stop(box.repo) not in typed(monkeypatch, line)


def test_a_terminal_that_has_loaded_nothing_goes_on(box, monkeypatch) -> None:
    unload(monkeypatch)
    assert "handed over to" in typed(monkeypatch, "sledgehammer dags list")


@pytest.mark.parametrize("told_by", ["the stack env file", "the command", "the command, with another one loaded"])
def test_a_command_that_is_told_of_another_secrets_file_goes_on(box, monkeypatch, told_by) -> None:
    other = box.tmp / "other.gpg"
    other.write_text(SECRETS.replace("oldpw", "otherpw"))
    if not told_by.endswith("loaded"):
        monkeypatch.delenv("SLEDGE_SECRETS_FILE")
        venv_sh.source(venv_sh.checkout(box.repo, secrets=SECRETS + "MORE=1\n"), monkeypatch)
    if told_by == "the stack env file":
        (box.tmp / "env.sh").write_text(f"export SLEDGE_SECRETS_FILE={other}\n")
        monkeypatch.setenv("SLEDGE_ENV_FILE", str(box.tmp / "env.sh"))
    else:
        monkeypatch.setenv("SLEDGE_SECRETS_FILE", str(other))
    assert "handed over to" in typed(monkeypatch, "sledgehammer dags list")
    # What the terminal has loaded is not what that file holds.
    assert row(box.run("show", answers=[PASSPHRASE])[1], "Airflow's database", "host") == (
        "barney.example.edu", "this shell's environment")


@pytest.mark.parametrize("line", ["sledgehammer dags list", "sledgehammer syn -t top"])
@pytest.mark.parametrize("secrets", ["its own", "none", "one file that you named for both"])
def test_a_command_of_another_checkout_asks_to_source_that_one(box, monkeypatch, secrets, line) -> None:
    other = venv_sh.checkout(box.tmp / "other", secrets=SECRETS + "MORE=1\n" if secrets == "its own" else "")
    if secrets != "one file that you named for both":
        monkeypatch.delenv("SLEDGE_SECRETS_FILE")
        venv_sh.source(venv_sh.checkout(box.repo, secrets=SECRETS + "MORE=2\n"), monkeypatch)
    monkeypatch.setattr(sledgehammer_cli, "REPO", str(other))
    assert (stop(other) in typed(monkeypatch, line)) == (secrets != "one file that you named for both")
    venv_sh.source(other, monkeypatch)
    assert stop(other) not in typed(monkeypatch, line)


@pytest.mark.parametrize("secrets_are", ["the same", "in another file, too", "in the file of the first one"])
def test_a_checkout_that_was_sourced_last_needs_no_other_one(box, monkeypatch, secrets_are) -> None:
    monkeypatch.delenv("SLEDGE_SECRETS_FILE")
    venv_sh.source(venv_sh.checkout(box.repo, secrets=SECRETS), monkeypatch)
    other = venv_sh.checkout(box.tmp / "other", secrets=SECRETS if secrets_are == "the same" else "")
    if secrets_are != "the same":
        file = box.repo / ".sledgehammer" / "airflow-secrets.env.gpg"
        if secrets_are == "in another file, too":
            file = shutil.copy(file, box.tmp / "copy.gpg")
        monkeypatch.setenv("SLEDGE_SECRETS_FILE", str(file))
    venv_sh.source(other, monkeypatch)
    monkeypatch.delenv("SLEDGE_SECRETS_FILE", raising=False)  # It was set for venv.sh only.
    monkeypatch.setattr(sledgehammer_cli, "REPO", str(other))
    if secrets_are != "in the file of the first one":
        shutil.rmtree(box.repo)
    assert os.environ[CONN] == OLD_CONN and "handed over to" in typed(monkeypatch, "sledgehammer dags list")


@pytest.mark.parametrize("sourced_one", ["is as it was", "has changed", "is gone"])
def test_a_hammer_that_cannot_be_sourced_goes_by_the_checkout_that_was(box, monkeypatch, sourced_one) -> None:
    if sourced_one == "has changed":
        box.secrets.write_text(SECRETS + "MORE=1\n")
    elif sourced_one == "is gone":
        shutil.rmtree(box.repo)
        box.secrets.unlink()
    monkeypatch.delenv("SLEDGE_SECRETS_FILE")
    monkeypatch.setattr(sledgehammer_cli, "REPO", str(venv_sh.checkout(box.tmp / "other", with_venv=False)))
    assert (stop(box.repo) in typed(monkeypatch, "sledgehammer mode")) == (sourced_one == "has changed")


@pytest.fixture
def server(box, monkeypatch):
    """The environment of the server that is started in this terminal."""
    def execvp(_, argv):
        import pty
        ends = pty.openpty()
        try:
            raise SystemExit(subprocess.run(argv, check=True, stdin=ends[1], stdout=subprocess.PIPE, text=True).stdout)
        finally:
            for end in ends:
                os.close(end)

    fake_postgres.executable(box.repo / ".venv" / "bin" / "airflow", "")
    (box.tmp / "server.py").write_text("import json, os\nprint(json.dumps(dict(os.environ)))\n")
    monkeypatch.setattr(os, "execvp", execvp)
    monkeypatch.setattr(sledgehammer_cli, "LAUNCHER", str(box.tmp / "server.py"))
    return lambda: json.loads(typed(monkeypatch, "sledgehammer lite").splitlines()[-1])


@pytest.mark.parametrize("loaded_by", ["the terminal", "the server"])
def test_the_commands_in_a_running_servers_tasks_keep_its_database(box, server, monkeypatch, loaded_by) -> None:
    if loaded_by == "the server":
        unload(monkeypatch)
    venv_sh.become(server(), monkeypatch)
    box.secrets.write_text(SECRETS + "MORE=1\n")
    assert os.environ[CONN] == OLD_CONN and "handed over to" in typed(monkeypatch, "sledgehammer dags list")


@pytest.mark.parametrize("since", ["another file is named", "none is named", "the secrets have changed"])
def test_a_server_uses_the_database_of_the_commands_in_its_terminal(box, server, monkeypatch, since) -> None:
    if since == "none is named":
        monkeypatch.delenv("SLEDGE_SECRETS_FILE")
    elif since == "another file is named":
        (box.tmp / "other.gpg").write_text(SECRETS.replace("oldpw", "otherpw"))
        monkeypatch.setenv("SLEDGE_SECRETS_FILE", str(box.tmp / "other.gpg"))
    else:
        box.secrets.write_text(SECRETS.replace("oldpw", "newpw"))
    changed = since == "the secrets have changed"  # The server loads them itself, and the commands ask for them.
    assert server()[CONN] == (OLD_CONN.replace("oldpw", "newpw") if changed else OLD_CONN)
    assert (stop(box.repo) in typed(monkeypatch, "sledgehammer dags list")) == changed


def test_a_server_of_another_checkout_uses_that_ones_database(box, server, monkeypatch) -> None:
    monkeypatch.delenv("SLEDGE_SECRETS_FILE")
    other = venv_sh.checkout(box.tmp / "other", secrets=SECRETS.replace("oldpw", "otherpw"))
    fake_postgres.executable(other / ".venv" / "bin" / "airflow", "")
    monkeypatch.setattr(sledgehammer_cli, "REPO", str(other))
    assert server()[CONN] == OLD_CONN.replace("oldpw", "otherpw")


def test_show_names_the_secrets_as_the_source(box) -> None:
    rc, out, err = box.run("show", answers=[PASSPHRASE])
    assert rc == 0, out + err
    assert row(out, "Airflow's database", "host") == ("barney.example.edu", f"the encrypted secrets {box.secrets}")
    assert "wins over" not in out and "no password for the cache" not in out


def test_a_stack_env_file_with_a_cache_of_its_own_is_named_with_its_password(box, monkeypatch) -> None:
    env_file = box.tmp / "env.sh"
    env_file.write_text("export HAMMER_PG_HOST=iris.example.edu HAMMER_PG_PASSWORD=irispw-7\n")
    monkeypatch.setenv("SLEDGE_ENV_FILE", str(env_file))
    rc, out, err = box.run("show", answers=[PASSPHRASE])
    assert rc == 0, out + err
    assert "from the encrypted secrets" in " ".join(row(out, "Cache", "password"))
    for name in ("HAMMER_PG_HOST", "HAMMER_PG_PASSWORD"):
        assert f"NOTE: {name} is set in the stack env file {env_file}. It wins over the encrypted secrets and " \
               f"{box.target} for the other sledgehammer commands and studio.\n" in out
    assert "irispw" not in out + err and "oldpw" not in out + err


@pytest.mark.parametrize("loaded", [True, False])
def test_a_connection_that_you_set_yourself_is_still_named(box, monkeypatch, loaded) -> None:
    monkeypatch.setenv("HAMMER_PG_PASSWORD", "mine")
    if loaded:
        monkeypatch.setenv(CONN, OLD_CONN.replace("5544", "5545"))
    else:
        monkeypatch.delenv("SLEDGE_SECRETS_LOADED")
    out = box.run("use", "local", answers=[PASSPHRASE, "n"])[1]
    for name in (CONN, "HAMMER_PG_PASSWORD"):
        assert f"WARNING: {name} is set in this shell's environment, so it keeps winning over this switch for " \
               "everything started from this shell until you unset it.\n" in out


def test_a_stack_env_file_with_the_same_database_goes_on_winning(box, monkeypatch) -> None:
    env_file = box.tmp / "env.sh"
    env_file.write_text(f"export {CONN}=postgresql://barney.example.edu:5544/airflow_alice HAMMER_PG_HOST=iris\n")
    monkeypatch.setenv("SLEDGE_ENV_FILE", str(env_file))
    out = box.run("configure", answers=[PASSPHRASE, *[""] * 5, "newpw", "newpw", "y", "n"])[1]
    assert f"WARNING: HAMMER_PG_HOST is set in the stack env file {env_file}, so it keeps winning over this switch " \
           "for the other sledgehammer commands and studio until you remove it from that file.\n" in out


@pytest.mark.parametrize("name, until", [("HAMMER_PG_PASSWORD", "unset it or source venv.sh"),
                                         ("HAMMER_PG_HOST", "unset it")])
@pytest.mark.parametrize("left_out", [True, False])
def test_what_the_stack_env_file_sets_too_is_named_with_that_file(box, monkeypatch, name, until, left_out) -> None:
    env_file = box.tmp / "env.sh"
    env_file.write_text(f"export {name}=theirs\n" + f"export {CONN}=postgresql://iris/db\n" * left_out)
    monkeypatch.setenv("SLEDGE_ENV_FILE", str(env_file))
    monkeypatch.setenv(name, "theirs")  # You have sourced that file here, too.
    out = box.run("use", "local", answers=[PASSPHRASE, "n"])[1]
    until = until if left_out else f"unset it and remove it from the stack env file {env_file}"
    assert f"WARNING: {name} is set in this shell's environment, so it keeps winning over this switch for " \
           f"everything started from this shell until you {until}.\n" in out


@pytest.mark.parametrize("told_not_to_load", [True, False])
def test_what_sourcing_venv_sh_again_ends_is_named_so(box, monkeypatch, told_not_to_load) -> None:
    env_file = box.tmp / "env.sh"
    env_file.write_text(f"export {CONN}={OLD_CONN} HAMMER_PG_HOST=iris.example.edu\n")
    monkeypatch.setenv("SLEDGE_ENV_FILE", str(env_file))
    monkeypatch.setenv("HAMMER_PG_PASSWORD", "mine")
    if told_not_to_load:
        monkeypatch.setenv("SLEDGE_NO_AUTO_SECRETS", "1")
    out = box.run("use", "local", answers=[PASSPHRASE, "n"])[1]
    file_goes, password_goes = ("remove it from that file", "unset it") if told_not_to_load else \
        ("source venv.sh", "unset it or source venv.sh")
    assert f"WARNING: HAMMER_PG_HOST is set in the stack env file {env_file}, so it keeps winning over this switch " \
           f"for the other sledgehammer commands and studio until you {file_goes}.\n" in out
    assert "WARNING: HAMMER_PG_PASSWORD is set in this shell's environment, so it keeps winning over this switch " \
           f"for everything started from this shell until you {password_goes}.\n" in out
