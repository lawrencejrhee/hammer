import os
import shutil
import subprocess
import sys

import pytest

from tests.utils import fake_postgres

VENV_SH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "venv.sh")
# uv's real activate script finds itself in bash and zsh; the stand-in bakes its path in.
ACTIVATE = 'export VIRTUAL_ENV="{venv}"\nexport PATH="$VIRTUAL_ENV/bin:$PATH"\n'

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None,
                                reason="venv.sh needs bash")


def _checkout(tmp_path, with_venv=True):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    with open(VENV_SH) as src:
        # Without BWRC's own file of tools, which a BWRC machine has.
        (checkout / "venv.sh").write_text(src.read().replace("\r\n", "\n").replace("/tools/C/", "/none/"))
    if with_venv:
        (checkout / ".venv" / "bin").mkdir(parents=True)
        (checkout / ".venv" / "bin" / "activate").write_text(ACTIVATE.format(venv=checkout / ".venv"))
    return checkout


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
                         env={"HOME": str(tmp_path / "home"), "PATH": "/usr/bin:/bin"})
    assert res.returncode == 0 and "trapped" not in res.stderr, res.stderr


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
    assert out["AH"] == ("" if other == "none" else str(hammer))


def test_relative_source_with_cdpath_set(tmp_path, shell) -> None:
    checkout = _checkout(tmp_path)
    out, _ = _source(tmp_path, tmp_path, "checkout/venv.sh", CDPATH="/tmp", shell=shell)
    assert out["AH"] == str(checkout)


def test_conda_entries_leave_the_rest_of_ld_library_path(tmp_path, shell) -> None:
    checkout = _checkout(tmp_path)
    out, _ = _source(tmp_path, checkout, "./venv.sh", shell=shell,
                     LD_LIBRARY_PATH="/opt/keep:/x/miniconda3/lib:/opt/keep2")
    assert out["LD"] == "/opt/keep:/opt/keep2"
