import os
import shutil
import signal
import subprocess
import sys

import pytest

from tests.utils import fake_postgres

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None,
                                reason="uv_setup.sh needs bash and a pty")

# Test names stay clear of conda, mamba, miniforge and pixi: uv_setup.sh drops PATH entries containing them.
STUBS = {
    "bin/uv": '#!/bin/sh\n[ "$1" = --version ] && echo "uv 0.0.0 (stub)"\nexit 0\n',
    "home/pg_local/usr/bin/pg_config": "#!/bin/sh\necho 'PostgreSQL 16 (stub)'\n",
    "checkout/tools/slang/slang": "#!/bin/sh\necho 'slang version 11.0.0 (stub)'\n",
    "checkout/.venv/bin/airflow": "#!/bin/sh\necho 3.1.0\n",
    "checkout/.venv/bin/sledgehammer": "#!/bin/sh\nexit 0\n",
}

# What gpg does when nobody types in its passphrase window, or Cancel is chosen there.
NO_PASSPHRASE = "#!/bin/sh\necho 'gpg: error creating passphrase: Operation cancelled' >&2\nexit 2\n"


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    return fake_postgres.system_tools(tmp_path_factory.mktemp("tools"))


def _install(tmp_path, tools, extra_path=(), answers=None, gpg="bin", gpg_text=fake_postgres.GPG, status=0, **more):
    log = tmp_path / "calls.log"
    scripts = [n for n in sorted(os.listdir(fake_postgres.REPO / "scripts"))
               if os.path.isfile(fake_postgres.REPO / "scripts" / n)]
    checkout = fake_postgres.checkout(tmp_path / "checkout", *scripts, venv=True, log=log)
    for rel, text in STUBS.items():
        fake_postgres.executable(tmp_path / rel, text)
    fake_postgres.executable(tmp_path / gpg / "gpg", gpg_text)
    (checkout / ".venv" / "bin" / "activate").write_text(
        f'export VIRTUAL_ENV="{checkout}/.venv" PATH="{checkout}/.venv/bin:$PATH"\n')
    home = tmp_path / "home"
    (home / "libnsl_local" / "usr" / "lib64").mkdir(parents=True)
    (home / "libnsl_local" / "usr" / "lib64" / "libnsl.so.1").write_text("")
    (home / ".bashrc").write_text("")
    secrets = tmp_path / "secrets.env.gpg"
    env = {"HOME": str(home), "USER": "alice", "TMPDIR": str(tmp_path),
           "PATH": os.pathsep.join((str(tmp_path / "bin"), *extra_path, tools)),
           "SLEDGE_NO_PLUGINS": "1", "SLEDGE_SECRETS_FILE": str(secrets), **more}
    argv = ["bash", str(checkout / "scripts" / "uv_setup.sh")]
    if answers is None:
        res = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env, timeout=120)
        out = res.stdout + res.stderr
        rc = res.returncode
    else:
        import pty
        master, slave = pty.openpty()
        try:
            # Tests that were started with & ignore Ctrl-C, and setup would inherit that.
            proc = subprocess.Popen(argv, stdin=slave, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, env=env, start_new_session=True,
                                    preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
            os.write(master, answers.encode())
            try:
                out, _ = proc.communicate(timeout=60)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                out, _ = proc.communicate()
                pytest.fail(f"uv_setup.sh waited for an answer it was not given:\n{out}")
            rc = proc.returncode
        finally:
            os.close(slave)
            os.close(master)
    assert rc == status, out
    written = dict(line.split("=", 1) for line in secrets.read_text().splitlines()) if secrets.exists() else {}
    return out, written, log, home / ".sledgehammer" / "postgres"


def _port(root) -> str:
    return dict(line.split(" = ", 1) for line in (root / "data" / "postgresql.conf").read_text().splitlines()
                if line.startswith("port = "))["port"]


def test_pressing_enter_throughout_sets_up_postgres_and_secrets_for_it(tmp_path, tools) -> None:
    pg_bin = fake_postgres.postgres(tmp_path / "pgbin", tmp_path / "calls.log")
    out, written, log, root = _install(tmp_path, tools, extra_path=(pg_bin,), answers="\n\n")
    assert "set up a local Postgres for SledgeHammer now? [Y/n]" in out
    assert len(fake_postgres.calls(log, "initdb")) == 1
    password = (root / "password").read_text().strip()
    assert written["AIRFLOW__DATABASE__SQL_ALCHEMY_CONN"] == \
        f"postgresql+psycopg2://alice:{password}@localhost:{_port(root)}/airflow_alice"
    assert written["HAMMER_PG_PASSWORD"] == password
    assert written["SLEDGE_PG_DIR"] == str(root)
    assert f"schema alice@localhost:{_port(root)}/sledgehammer_studio" in fake_postgres.calls(log, "schema")
    assert password not in out
    assert "\nSetup complete. Type this first in every terminal, this one too:\n" \
        f"    source {tmp_path}/checkout/venv.sh\n" in out


def test_postgres_installs_through_a_package_manager_the_cleanup_took_off_path(tmp_path, tools) -> None:
    pg_bin = fake_postgres.postgres(tmp_path / "pgbin", tmp_path / "calls.log")
    manager = fake_postgres.conda(tmp_path / "miniforge3" / "bin", tmp_path / "calls.log", pg_bin)
    out, written, log, root = _install(tmp_path, tools, extra_path=(manager,), answers="\n\n")
    assert "neutralized for a clean build" in out
    assert len(fake_postgres.calls(log, "conda create")) == 1
    assert (root / "bindir").read_text().strip() == str(tmp_path / "home" / ".sledgehammer" / "pg-env" / "bin")
    assert written["AIRFLOW__DATABASE__SQL_ALCHEMY_CONN"].endswith(f"@localhost:{_port(root)}/airflow_alice")


def test_no_leaves_the_secrets_prompts_as_they_were(tmp_path, tools) -> None:
    pg_bin = fake_postgres.postgres(tmp_path / "pgbin", tmp_path / "calls.log")
    out, written, log, root = _install(tmp_path, tools, extra_path=(pg_bin,), answers="n\n\n\n\n\n\npw\npw\n")
    assert "skipped. Create one later: sledgehammer postgres use local" in out
    assert fake_postgres.calls(log, "initdb") == []
    assert written["AIRFLOW__DATABASE__SQL_ALCHEMY_CONN"] == \
        "postgresql+psycopg2://alice:pw@localhost:5544/airflow_alice"


@pytest.mark.parametrize("no", ["n", "N", "no", "No"])
def test_no_to_both_questions_makes_neither(tmp_path, tools, no) -> None:
    out, written, log, root = _install(tmp_path, tools, answers=f"{no}\n{no}\n\n\n\n\npw\npw\n")
    assert "skipped. Create one later" in out and "skipped. Airflow won't start until these exist." in out
    assert written == {} and fake_postgres.calls(log, "initdb") == []
    end = out.split("=== done ===\n")[1]
    assert end.startswith("Type this first in every terminal, this one too:\n") and "has no database yet" in end
    assert "Setup complete" not in out


@pytest.mark.parametrize("where", ["at home", "on another disk"])
@pytest.mark.parametrize("secrets", ["not wanted", "end of input", "cancelled in the passphrase window"])
def test_without_secrets_the_next_step_finds_the_new_postgres(tmp_path, tools, secrets, where) -> None:
    pg_bin = fake_postgres.postgres(tmp_path / "pgbin", tmp_path / "calls.log")
    other = {"SLEDGE_PG_DIR": str(tmp_path / "big disk" / "pg")} if where == "on another disk" else {}
    out, written, log, root = _install(tmp_path, tools, extra_path=(pg_bin,), gpg_text=NO_PASSPHRASE, **other,
                                       answers={"not wanted": "\nn\n", "end of input": "\n\x04"}.get(secrets, "\n\n"))
    assert written == {} and len(fake_postgres.calls(log, "initdb")) == 1
    command = "sledgehammer postgres use local"
    if other:
        command = "env SLEDGE_PG_DIR=" + other["SLEDGE_PG_DIR"].replace(" ", r"\ ") + " " + command
    said = "no secrets were made." if secrets.startswith("cancelled") else "skipped."
    assert f"  {said} Airflow won't start until these exist.\n  create them later: {command}\n" in out
    end = out.split("=== done ===")[1]
    assert f"Make them with:\n    {command}\nThen start the stack" in end
    assert "no database" not in end and "Setup complete" not in end and "secrets-create" not in out


def test_without_secrets_the_pip_way_names_the_next_step_too(tmp_path, tools) -> None:
    pg_bin = fake_postgres.postgres(tmp_path / "pgbin", tmp_path / "calls.log")
    out, written, log, root = _install(tmp_path, tools, extra_path=(pg_bin,), answers="\nn\n",
                                       SLEDGE_SETUP_PYTHON=str(tmp_path / "checkout" / ".venv" / "bin" / "python"))
    assert written == {} and len(fake_postgres.calls(log, "initdb")) == 1
    end = out.split("=== done ===")[1]
    assert "Make them with:\n    sledgehammer postgres use local\nThen start the stack" in end
    assert "no database" not in end and "Setup complete" not in end


def test_a_postgres_folder_of_your_own_is_named_before_anything_is_in_it(tmp_path, tools) -> None:
    out, written, log, root = _install(tmp_path, tools, answers="n\nn\n", SLEDGE_PG_DIR="/big disk/pg")
    command = r"env SLEDGE_PG_DIR=/big\ disk/pg sledgehammer postgres use local"
    assert f"  create them later: {command}, or for" in out
    assert f"Make your own Postgres with:\n    {command}\n" in out


@pytest.mark.parametrize("answers", ["n\nn\n", "n\n\n\n\n\n\npw\npw\n", "\x04\x04", None],
                         ids=["no to both", "cancelled in the passphrase window", "end of input", "no terminal"])
def test_without_a_postgres_the_next_step_is_a_command_that_makes_or_names_one(tmp_path, tools, answers) -> None:
    out, written, log, root = _install(tmp_path, tools, answers=answers, gpg_text=NO_PASSPHRASE)
    assert written == {} and fake_postgres.calls(log, "initdb") == []
    assert "  create them later: sledgehammer postgres use local, or for a Postgres that you have: " \
        "sledgehammer postgres configure" in out.splitlines()
    end = out.split("=== done ===")[1]
    assert "has no database yet" in end and "Setup complete" not in end and "secrets-create" not in out


def test_ctrl_c_in_the_passphrase_window_stops_the_setup(tmp_path, tools) -> None:
    pg_bin = fake_postgres.postgres(tmp_path / "pgbin", tmp_path / "calls.log")
    out, written, log, root = _install(tmp_path, tools, extra_path=(pg_bin,), answers="\n\n", status=-signal.SIGINT,
                                       gpg_text="#!/bin/sh\nkill -INT 0\nsleep 5\n")
    assert written == {} and "create them later" not in out and "=== done ===" not in out


def test_a_secrets_file_named_with_a_tilde_is_found_again(tmp_path, tools) -> None:
    pg_bin = fake_postgres.postgres(tmp_path / "pgbin", tmp_path / "calls.log")
    out, written, log, root = _install(tmp_path, tools, extra_path=(pg_bin,), answers="\n\n",
                                       SLEDGE_SECRETS_FILE="~/private/s.gpg")
    assert (tmp_path / "home" / "private" / "s.gpg").is_file() and "\nSetup complete." in out


def test_a_gpg_that_the_cleanup_took_off_path_encrypts_the_secrets(tmp_path, tools) -> None:
    pg_bin = fake_postgres.postgres(tmp_path / "pgbin", tmp_path / "calls.log")
    out, written, log, root = _install(tmp_path, tools, extra_path=(pg_bin, str(tmp_path / "miniforge3" / "bin")),
                                       answers="\n\n", gpg="miniforge3/bin")
    assert "neutralized for a clean build" in out and written["SLEDGE_PG_DIR"] == str(root)


def test_a_failed_local_setup_falls_back_to_the_secrets_prompts(tmp_path, tools) -> None:
    out, written, log, root = _install(tmp_path, tools, answers="\n\n\n\n\n\npw\npw\n")
    assert "no Postgres found" in out
    assert "  the local Postgres setup did not finish; the secrets step below asks which Postgres to use." \
        in out.splitlines()
    assert written["AIRFLOW__DATABASE__SQL_ALCHEMY_CONN"] == \
        "postgresql+psycopg2://alice:pw@localhost:5544/airflow_alice"
    assert "SLEDGE_PG_DIR" not in written


def test_without_a_tty_the_step_names_the_script(tmp_path, tools) -> None:
    pg_bin = fake_postgres.postgres(tmp_path / "pgbin", tmp_path / "calls.log")
    out, written, log, root = _install(tmp_path, tools, extra_path=(pg_bin,))
    assert "  no tty, skipping. Create one later: ./scripts/sledge-local-postgres.sh" in out.splitlines()
    assert fake_postgres.calls(log, "initdb") == []
    assert written == {}
