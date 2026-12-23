import os
import shutil
import subprocess
import sys

import pytest

from tests.utils import fake_postgres, venv_sh

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None,
                                reason="venv.sh needs bash")


def _checkout(tmp_path, with_venv=True, name="checkout", secrets=""):
    return venv_sh.checkout(tmp_path / name, with_venv, secrets)


# venv.sh is sourced from people's login shells, and zsh is the macOS default.
SHELLS = [s for s in ("bash", "zsh") if shutil.which(s)]


@pytest.fixture(params=SHELLS)
def shell(request):
    return request.param


def _source(tmp_path, cwd, script, shell="bash", **env):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    cmd = (f'source {script}; echo "RC=$?"; echo "AH=${{AIRFLOW_HOME:-}}"; '
           'echo "VE=${VIRTUAL_ENV:-}"; echo "PATH=$PATH"; echo "LD=${LD_LIBRARY_PATH:-}"')
    argv = [shell, "-f", "-c", cmd] if shell == "zsh" else [shell, "-c", cmd]
    res = subprocess.run(argv, cwd=str(cwd), stdin=subprocess.DEVNULL,
                         capture_output=True, text=True,
                         env={"HOME": str(home), "PATH": "/usr/bin:/bin", **env})
    out = dict(line.split("=", 1) for line in res.stdout.splitlines()
               if line.split("=", 1)[0] in ("RC", "AH", "VE", "PATH", "LD"))
    return out, res.stderr


def test_sourcing_from_another_directory_activates_the_checkout(tmp_path, shell) -> None:
    checkout = _checkout(tmp_path)
    (tmp_path / "elsewhere").mkdir()
    out, _ = _source(tmp_path, tmp_path / "elsewhere", checkout / "venv.sh", shell=shell)
    assert out["AH"] == str(checkout)
    assert out["VE"] == str(checkout / ".venv")


def test_venv_bin_precedes_local_bin(tmp_path, shell) -> None:
    checkout = _checkout(tmp_path)
    out, _ = _source(tmp_path, checkout, "./venv.sh", shell=shell)
    path = out["PATH"].split(":")
    assert path.index(str(checkout / ".venv" / "bin")) < path.index(str(tmp_path / "home" / ".local" / "bin"))


# The start of the function that older setups wrote into ~/.bashrc, and one of your own.
OLD_FUNCTION = 'sledgehammer() {\n    [ -f "$repo/scripts/airflow-standalone-ldap.py" ] || echo old\n}\n'
OWN_FUNCTION = "sledgehammer() {\n    echo mine\n}\n"


@pytest.mark.parametrize("function,runs", [("", "sourced"), (OLD_FUNCTION, "sourced"), (OWN_FUNCTION, "mine")])
def test_the_sourced_checkouts_command_runs(tmp_path, shell, function, runs) -> None:
    checkout = _checkout(tmp_path)
    for directory, says in ((checkout / ".venv" / "bin", "sourced"), (tmp_path / "home" / ".local" / "bin", "linked"),
                            (tmp_path / "env", "installed")):
        fake_postgres.executable(directory / "sledgehammer", f"#!/bin/sh\necho {says}\n")
    script = f"{function}source {checkout}/venv.sh > /dev/null\nsledgehammer\n"
    argv = [shell, "-f", "-c", script] if shell == "zsh" else [shell, "-c", script]
    res = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                         env={"HOME": str(tmp_path / "home"), "PATH": f"{tmp_path}/env:/usr/bin:/bin"})
    assert res.stdout == f"{runs}\n", res.stderr


@pytest.mark.parametrize("airflow", [True, False])
def test_only_a_checkout_with_airflow_is_checked_for_psycopg2(tmp_path, shell, airflow) -> None:
    checkout = _checkout(tmp_path)
    fake_postgres.executable(checkout / ".venv" / "bin" / "python3", "#!/bin/sh\necho 'No module' >&2\nexit 1\n")
    if airflow:
        fake_postgres.executable(checkout / ".venv" / "bin" / "airflow", "#!/bin/sh\n")
    _, err = _source(tmp_path, checkout, "./venv.sh", shell=shell)
    assert ("psycopg2 cannot load" in err) == airflow


def test_a_checkout_that_was_copied_or_renamed_is_not_activated(tmp_path, shell) -> None:
    checkout = _checkout(tmp_path)
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(checkout / ".venv")], check=True)
    out, err = _source(tmp_path, tmp_path, checkout / "venv.sh", shell=shell)
    assert (out["RC"], out["VE"]) == ("0", str(checkout / ".venv")), err
    copy = shutil.copytree(checkout, tmp_path / "copy", symlinks=True)
    out, err = _source(tmp_path, tmp_path, copy / "venv.sh", shell=shell)
    assert out["RC"] != "0" and f"{copy}/.venv was made for {checkout}," in err
    assert (out["AH"], out["VE"]) == ("", "") and "/.venv/bin" not in out["PATH"]


def test_a_script_that_traps_errors_meets_none(tmp_path) -> None:
    trap = "trap 'echo trapped: $BASH_COMMAND >&2' ERR"
    res = subprocess.run(["bash", "-c", f"set -Eeuo pipefail\n{trap}\nsource {_checkout(tmp_path)}/venv.sh\n"],
                         stdin=subprocess.DEVNULL, capture_output=True, text=True,
                         env={"HOME": str(tmp_path / "home"), "PATH": "/usr/bin:/bin", "SLEDGE_SECRETS_SUM": "1:1",
                              "SLEDGE_SECRETS_LOADED": "ONE=1:1 TWO=2:2", "TWO": "2"})
    assert res.returncode == 0 and "trapped" not in res.stderr, res.stderr


CONN = "AIRFLOW__DATABASE__SQL_ALCHEMY_CONN"


def _shell(tmp_path, shell, script, shows=(CONN,), stdin=subprocess.DEVNULL, gpg="", **env) -> list:
    """The lines that this script prints where gpg shows a file as it is and airflow shows these settings."""
    fake_postgres.executable(tmp_path / "bin" / "gpg", f'{venv_sh.GPG}echo asked >> "{tmp_path}/asked"\n{gpg}')
    fake_postgres.executable(tmp_path / "bin" / "airflow",
                             f'#!/bin/sh\necho "{", ".join(f"${name}" for name in shows)}"\n')
    argv = [shell, "-f", "-c", script] if shell == "zsh" else [shell, "-c", script]
    res = subprocess.run(argv, stdin=stdin, stdout=subprocess.PIPE, text=True, check=True, timeout=60,
                         env={"HOME": str(tmp_path / "home"), "PATH": f"{tmp_path}/bin:/usr/bin:/bin", **env})
    return res.stdout.splitlines()


def _asked(tmp_path) -> int:
    return (tmp_path / "asked").read_text().count("asked")


@pytest.fixture
def terminal():
    import pty
    master, tty = pty.openpty()
    yield tty
    os.close(tty)
    os.close(master)


def _switch(tmp_path, name="first", secrets=f"{CONN}=new db") -> str:
    return f"echo '{secrets}' > {tmp_path}/{name}/.sledgehammer/airflow-secrets.env.gpg\n"


def _type(tmp_path, *lines) -> str:
    """These lines, each of which can be the name of a checkout to source, with airflow after each."""
    return "".join(f"source {tmp_path}/{line}/venv.sh > /dev/null\nairflow\n" if (tmp_path / line).is_dir() else
                   f"{line}\nairflow\n" for line in lines)


def test_sourcing_loads_the_secrets_that_this_checkout_has_now(tmp_path, shell) -> None:
    _checkout(tmp_path, name="first",
              secrets=f"# note\n{CONN}='first db'\nexport HAMMER_PG_PASSWORD=pw1\nSLEDGE_PG_DIR=/pg 1\n")
    _checkout(tmp_path, name="second", secrets=f"{CONN}=second db\nHAMMER_PG_PASSWORD=pw2")
    _checkout(tmp_path, name="without")
    unload = f"unset {CONN}\n"
    out = _shell(tmp_path, shell, shows=(CONN, "HAMMER_PG_PASSWORD", "SLEDGE_PG_DIR", "MINE"), MINE="mine",
                 script=_type(tmp_path, "first", "first") + unload + _type(tmp_path, "first") + unload
                 + _type(tmp_path, "second", "without", "first") + _switch(tmp_path) + _type(tmp_path, "first"))
    first, second = "first db, pw1, /pg 1, mine", "second db, pw2, , mine"
    assert out == [first, first, first, second, ", , , mine", first, "new db, , , mine"]
    assert _asked(tmp_path) == 5


def test_airflow_stops_after_a_switch_until_you_source_it_again(tmp_path, shell) -> None:
    checkout = _checkout(tmp_path, name="my first", secrets=f"{CONN}=old db\n")
    source = f"source '{checkout}/venv.sh' > /dev/null\n"
    switch = f"echo '{CONN}=new db' > '{checkout}/.sledgehammer/airflow-secrets.env.gpg'\n"
    out = _shell(tmp_path, shell, f"{source}airflow\n{switch}airflow 2>&1 || echo stopped\n{source}airflow")
    assert out == ["old db", "[sledge] the secrets have changed since this terminal loaded them.",
                   f"         Load them again first, with: source {tmp_path}/my\\ first/venv.sh", "stopped", "new db"]


@pytest.mark.parametrize("changed, stops", [("first", False), ("second", True)])
def test_of_two_checkouts_with_the_same_secrets_the_one_sourced_last_counts(tmp_path, shell, changed, stops) -> None:
    for name in ("first", "second"):
        _checkout(tmp_path, name=name, secrets=f"{CONN}=old db\n")
    out = _shell(tmp_path, shell, f"{_type(tmp_path, 'first', 'second')}{_switch(tmp_path, changed)}"
                                  "export AIRFLOW_HOME=/elsewhere\nairflow 2>&1\n:")
    assert out[:2] == ["old db"] * 2 and _asked(tmp_path) == 1
    assert out[-1] == (f"         Load them again first, with: source {tmp_path}/second/venv.sh" if stops else "old db")


def test_a_switch_while_you_type_the_passphrase_counts_too(tmp_path, shell) -> None:
    checkout = _checkout(tmp_path, name="first", secrets=f"{CONN}=old db\n")
    script = f"source {checkout}/venv.sh > /dev/null\nairflow\nairflow 2> /dev/null || echo stopped"
    assert _shell(tmp_path, shell, script, gpg=_switch(tmp_path)) == ["old db", "stopped"]


ALIASES = "[ -n \"$ZSH_VERSION\" ] || shopt -s expand_aliases\n"


def test_an_alias_does_not_change_the_checksum_that_the_commands_compare(tmp_path, shell) -> None:
    secrets = f"{CONN}=first db\n"
    _checkout(tmp_path, name="first", secrets=secrets)
    out = _shell(tmp_path, shell, f"{ALIASES}alias cat='cat -n'\n{_type(tmp_path, 'first')}",
                 shows=("SLEDGE_SECRETS_SUM",))
    assert out == [":".join(subprocess.run(["cksum"], input=secrets, stdout=subprocess.PIPE, text=True).stdout.split())]


@pytest.mark.parametrize("name", ["awk", "cksum", "paste", "printenv", "tr"])
@pytest.mark.parametrize("make", ["alias {}='echo mine'\n", "{}() {{ echo mine; }}\n"], ids=["alias", "function"])
def test_a_command_of_your_own_with_the_name_of_a_tool_changes_nothing(tmp_path, shell, name, make) -> None:
    _checkout(tmp_path, name="first", secrets=f"{CONN}=first db\nSLEDGE_PG_DIR=/yours\n")
    _checkout(tmp_path, name="second", secrets=f"{CONN}=second db\n")
    out = _shell(tmp_path, shell, f"{ALIASES}{make.format(name)}{_type(tmp_path, 'first', 'second', 'first')}"
                                  "echo $PATH\n", shows=(CONN, "SLEDGE_PG_DIR"), SLEDGE_PG_DIR="/yours")
    home = tmp_path / "home"
    assert out == ["first db, /yours", "second db, /yours", "first db, /yours",
                   f"{tmp_path}/first/.venv/bin:{home}/pg_local/usr/bin:{home}/.local/bin:{tmp_path}/bin:/usr/bin:/bin"]


def test_a_script_that_ends_at_an_error_goes_on_without_secrets_that_it_cannot_read(tmp_path, shell) -> None:
    checkout = _checkout(tmp_path, name="first", secrets=f"{CONN}=first db\n")
    fake_postgres.executable(tmp_path / "bin" / "cat", "#!/bin/sh\nexit 1\n")  # What root may read, too.
    script = f"set -euo pipefail\nsource {checkout}/venv.sh > /dev/null\nairflow\necho goes on\n"
    assert _shell(tmp_path, shell, script, shows=("USER",)) == ["", "goes on"]


@pytest.mark.parametrize("export", ["export ", ""], ids=["exported", "only-set"])
def test_the_commands_read_the_file_that_you_named_from_where_you_sourced_it(tmp_path, shell, export) -> None:
    _checkout(tmp_path, name="first")
    (tmp_path / "mine.gpg").write_text(f"{CONN}=my db\n")
    script = f"cd /\n{export}SLEDGE_SECRETS_FILE=mine.gpg\nsource {tmp_path}/first/venv.sh > /dev/null\n" \
             f"cd {tmp_path}\n{_type(tmp_path, 'first', 'cd /', 'first')}"
    assert _shell(tmp_path, shell, script, shows=(CONN, "SLEDGE_SECRETS_FILE")) == [f"my db, {tmp_path}/mine.gpg"] * 3


def test_in_a_terminal_the_one_sourced_last_counts_also_in_a_shell_started_there(tmp_path, shell, terminal) -> None:
    for name in ("first", "second"):
        checkout = _checkout(tmp_path, name=name, secrets=f"{CONN}={name} db\n")
        fake_postgres.executable(checkout / ".venv" / "bin" / "sledgehammer", f'#!/bin/sh\necho "{name}: ${CONN}"\n')
    first, second = (f"source {tmp_path}/{name}/venv.sh > /dev/null; sledgehammer" for name in ("first", "second"))
    out = _shell(tmp_path, shell, f"{first}\n{second}\n{first}\n{shell} -c '{second}'\n", stdin=terminal)
    assert out == ["first: first db", "second: second db"] * 2


@pytest.mark.parametrize("has_secrets", [True, False])
def test_in_a_terminal_with_another_database_it_says_how_to_load_the_secrets(tmp_path, shell, terminal,
                                                                             has_secrets) -> None:
    _checkout(tmp_path, name="first", secrets=f"{CONN}=first db\nHAMMER_PG_PASSWORD=pw\n" if has_secrets else "")
    source = f"source {tmp_path}/first/venv.sh 2>&1 > /dev/null\nairflow\n"
    out = _shell(tmp_path, shell, f"{source}unset {CONN} HAMMER_PG_PASSWORD\n{source}{source}", stdin=terminal,
                 shows=(CONN, "HAMMER_PG_PASSWORD"), **{CONN: "old db", "HAMMER_PG_PASSWORD": "old pw"})
    said = [f"[sledge] {CONN} was set here before, so the secrets are not loaded.",
            "         To load them, type this and source venv.sh again:", f"         unset {CONN} HAMMER_PG_PASSWORD"]
    loading = "[sledge] loading secrets (enter your GPG passphrase if asked) ..."
    assert out == ([*said, "old db, old pw", loading, "first db, pw", "first db, pw"] if has_secrets else
                   ["old db, old pw", ", ", ", "])


@pytest.mark.parametrize("then", ["another checkout", "its secrets changed"])
def test_a_file_that_you_source_after_it_keeps_all_its_settings(tmp_path, shell, then) -> None:
    for name in ("first", "second"):
        _checkout(tmp_path, name=name, secrets=f"{CONN}={name} db\nHAMMER_PG_PASSWORD={name} pw\n")
    (tmp_path / "stack.sh").write_text(f"export {CONN}='stack db' HAMMER_PG_HOST=stack\n"
                                       "export HAMMER_PG_PASSWORD='stack pw'\n")
    other = _type(tmp_path, "second") if then == "another checkout" else _switch(tmp_path) + _type(tmp_path, "first")
    out = _shell(tmp_path, shell, f"{_type(tmp_path, 'first')}source {tmp_path}/stack.sh\n{other}{other}"
                                  f"unset {CONN} HAMMER_PG_HOST HAMMER_PG_PASSWORD\n{other}",
                 shows=(CONN, "HAMMER_PG_HOST", "HAMMER_PG_PASSWORD"))
    stack = "stack db, stack, stack pw"
    last = "second db, , second pw" if then == "another checkout" else "new db, , "
    assert out == ["first db, , first pw", stack, stack, last]


def test_what_you_set_yourself_stays(tmp_path, shell) -> None:
    _checkout(tmp_path, name="first", secrets=f"{CONN}=first db\nHAMMER_PG_PASSWORD=pw\nSLEDGE_PG_DIR=/pg\n")
    _checkout(tmp_path, name="without")
    mine = "export HAMMER_PG_PASSWORD=mine"
    out = _shell(tmp_path, shell, _type(tmp_path, "first", mine, "without", f"export {CONN}=mine", "first"),
                 shows=(CONN, "HAMMER_PG_PASSWORD", "SLEDGE_PG_DIR"))
    assert out == ["first db, pw, /pg", "first db, mine, /pg", ", mine, ", "mine, mine, ", "mine, mine, "]


def test_with_a_connection_of_your_own_all_that_was_loaded_stays(tmp_path, shell) -> None:
    _checkout(tmp_path, name="first", secrets=f"{CONN}=first db\nHAMMER_PG_PASSWORD=pw\n")
    _checkout(tmp_path, name="without")
    after = f"{_switch(tmp_path)}airflow\n{_type(tmp_path, 'without')}"
    out = _shell(tmp_path, shell, _type(tmp_path, "first", f"export {CONN}=mine") + after,
                 shows=(CONN, "HAMMER_PG_PASSWORD"))
    assert out == ["first db, pw"] + ["mine, pw"] * 3


@pytest.mark.parametrize("named", ["{}/home/mine.gpg", "~/mine.gpg", None])
def test_what_you_had_set_to_the_same_and_a_file_of_your_own_stay(tmp_path, shell, named) -> None:
    _checkout(tmp_path, name="first", secrets=f"{CONN}=first db\nSLEDGE_PG_DIR=/scratch/pg\n")
    _checkout(tmp_path, name="second", secrets=f"{CONN}=second db\n")
    fake_postgres.executable(tmp_path / "home" / "mine.gpg", f"{CONN}=my db\n")
    own = {"SLEDGE_SECRETS_FILE": named.format(tmp_path)} if named else {}
    out = _shell(tmp_path, shell, _type(tmp_path, "first", "second"), shows=(CONN, "SLEDGE_PG_DIR"),
                 SLEDGE_PG_DIR="/scratch/pg", **own)
    assert out == [f"{'my' if own else name} db, /scratch/pg" for name in ("first", "second")]


def test_what_came_onto_path_since_stays_when_another_one_is_sourced(tmp_path, shell) -> None:
    first, second = (_checkout(tmp_path, name=name) for name in ("first", "second"))
    for checkout in (first, second):
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(checkout / ".venv")], check=True)
    out = _shell(tmp_path, shell, f"source {first}/venv.sh > /dev/null\nexport PATH=/tools/bin:$PATH:/more/bin\n"
                 f"for one in {second} {first} {first}; do source $one/venv.sh > /dev/null; echo $PATH; done\n"
                 "deactivate; echo $PATH\n")
    home = tmp_path / "home"
    rest = f"{home}/pg_local/usr/bin:{home}/.local/bin:/tools/bin:{tmp_path}/bin:/usr/bin:/bin:/more/bin"
    assert out == [f"{one}/.venv/bin:{rest}" for one in (second, first, first)] + [rest]


@pytest.mark.parametrize("other", ["sourced", "deactivated since", "none"])
def test_missing_venv_fails_loudly(tmp_path, shell, other) -> None:
    checkout, hammer = _checkout(tmp_path, with_venv=False), tmp_path / "other"
    fake_postgres.executable(hammer / ".venv" / "bin" / "sledgehammer", "")
    path = f"{hammer}/.venv/bin:/usr/bin:/bin" if other == "sourced" else "/usr/bin:/bin"
    out, err = _source(tmp_path, tmp_path, checkout / "venv.sh", shell=shell, PATH=path,
                       **({} if other == "none" else {"AIRFLOW_HOME": str(hammer)}))
    assert out["RC"] != "0"
    assert "no venv at" in err and f"cd {checkout} && sledgehammer setup\n" in err
    # With no Hammer sourced there may be no sledgehammer command yet.
    assert (f"pip install -e {checkout}\n" in err) == (other != "sourced")
    assert out["AH"] == ("" if other == "none" else str(hammer)) and out["PATH"] == path


def test_relative_source_with_cdpath_set(tmp_path, shell) -> None:
    checkout = _checkout(tmp_path)
    out, _ = _source(tmp_path, tmp_path, "checkout/venv.sh", CDPATH="/tmp", shell=shell)
    assert out["AH"] == str(checkout)


def test_conda_entries_leave_the_rest_of_ld_library_path(tmp_path, shell) -> None:
    checkout = _checkout(tmp_path)
    out, _ = _source(tmp_path, checkout, "./venv.sh", shell=shell,
                     LD_LIBRARY_PATH="/opt/keep:/x/miniconda3/lib:/opt/keep2")
    assert out["LD"] == "/opt/keep:/opt/keep2"
