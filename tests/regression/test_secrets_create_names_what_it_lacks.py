import os
import shutil
import subprocess
import sys

import pytest

from tests.utils import fake_postgres
from tests.utils.postgres_switch import Sandbox

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None,
                                reason="sledge-secrets-create.sh needs bash")


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    return fake_postgres.system_tools(tmp_path_factory.mktemp("tools"))


def _create(tmp_path, tools, python="#!/bin/sh\necho stub\n", gpg=fake_postgres.GPG):
    """Run the script, for someone whose shell does not set USER, with Enter for every question but the password."""
    checkout = fake_postgres.checkout(tmp_path / "checkout", "sledge-secrets-create.sh")
    fake_postgres.executable(checkout / ".venv" / "bin" / "python", python)
    if gpg:
        fake_postgres.executable(tmp_path / "bin" / "gpg", gpg)
    (tmp_path / "pw").write_text("s3cret\n")
    res = subprocess.run(["bash", str(checkout / "scripts" / "sledge-secrets-create.sh")], input="\n\n\n\n",
                         capture_output=True, text=True, timeout=60,
                         env={"HOME": str(tmp_path), "TMPDIR": str(tmp_path),
                              "SLEDGE_PG_PASSWORD_FILE": str(tmp_path / "pw"),
                              "PATH": os.pathsep.join((str(tmp_path / "bin"), tools))})
    return res, checkout / ".sledgehammer"


def test_without_gpg_it_says_what_to_install_and_makes_nothing(tmp_path, tools) -> None:
    res, folder = _create(tmp_path, tools, gpg="")
    assert res.returncode != 0 and "gnupg on Debian" in res.stderr and not folder.exists()


def test_before_airflow_is_installed_it_names_setup_and_makes_nothing(tmp_path, tools) -> None:
    res, folder = _create(tmp_path, tools, python='#!/bin/sh\ncase "$*" in *cryptography*) exit 1 ;; esac\n')
    assert res.returncode != 0 and "run this first: sledgehammer setup" in res.stderr and not folder.exists()


def test_a_shell_that_does_not_set_user_gets_the_login_name(tmp_path, tools) -> None:
    res, folder = _create(tmp_path, tools)
    assert res.returncode == 0, res.stderr
    me = subprocess.run(["id", "-un"], capture_output=True, text=True, check=True).stdout.strip()
    assert f"postgresql+psycopg2://{me}:s3cret@localhost:5544/airflow_{me}" \
        in (folder / "airflow-secrets.env.gpg").read_text()


def test_a_switch_that_cannot_make_the_secrets_leaves_no_empty_folder(tmp_path, monkeypatch, capsys, tools) -> None:
    box = Sandbox(tmp_path, monkeypatch, capsys, tools, secrets=None)
    folder = tmp_path / "new"
    monkeypatch.setenv("SLEDGE_SECRETS_FILE", str(folder / "airflow-secrets.env.gpg"))
    fake_postgres.executable(tmp_path / "gpgbin" / "gpg", "#!/bin/sh\nexit 2\n")
    try:
        rc, out, err = box.run("use", "local", answers=["y", "local"])
        assert rc == 1 and "could not create" in err, out + err
        assert not folder.exists()
    finally:
        box.restore()
