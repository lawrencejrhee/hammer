import os
import shutil
import sys

import pytest

from tests.utils import fake_postgres, pip_setup

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None,
                                reason="uv_setup.sh needs bash")


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    return fake_postgres.system_tools(tmp_path_factory.mktemp("tools"))


def test_setup_installs_hammer_airflow_and_the_postgres_driver_with_pip_into_the_checkouts_venv(tmp_path,
                                                                                              tools) -> None:
    box = pip_setup.Box(tmp_path, tools)
    res = box.run("setup")
    assert res.returncode == 0, res.stdout + res.stderr
    pip = "venv -m pip --disable-pip-version-check install "
    first = [
        pip + "-e .",
        pip + "apache-airflow==3.1.8 asyncpg>=0.30.0,<1 apache-airflow-providers-edge3==3.1.0 "
              f"--constraint {pip_setup.CONSTRAINT}",
        pip + f"psycopg2-binary>=2.9.11,<3 --constraint {pip_setup.CONSTRAINT}",
    ]
    assert [c for c in box.calls("venv") if " install " in c] == first
    assert box.calls("env -m") == [f"env -m venv {box.venv}"]
    assert "=== done ===" in res.stdout.splitlines()
    assert os.readlink(box.home / ".local" / "bin" / "sledgehammer") == str(box.venv / "bin" / "sledgehammer")
    box.log.unlink()
    assert box.run("setup").returncode == 0
    assert [c for c in box.calls("venv") if " install " in c] == first[:2] and box.calls("env -m") == []


def test_setup_runs_no_uv_download_compiler_or_system_package_manager(tmp_path, tools) -> None:
    box = pip_setup.Box(tmp_path, tools)
    res = box.run("setup")
    assert res.returncode == 0, res.stdout + res.stderr
    assert {name: box.calls(name) for name in pip_setup.REFUSED_TOOLS} == {n: [] for n in pip_setup.REFUSED_TOOLS}
    assert "PATH" not in (box.home / ".bashrc").read_text()


def test_setup_installs_the_plugins_beside_the_checkout_with_pip(tmp_path, tools) -> None:
    box = pip_setup.Box(tmp_path, tools)
    plugin = box.checkout.parent / "hammer-fake16-plugin"
    plugin.mkdir()
    (plugin / "pyproject.toml").write_text("")
    res = box.run("setup")
    assert res.returncode == 0, res.stdout + res.stderr
    assert f"venv -m pip --disable-pip-version-check install -e {plugin}" in box.calls("venv")
    assert box.calls("uv") == []


def test_setup_warns_about_another_checkouts_copy_but_never_about_this_ones(tmp_path, tools) -> None:
    box = pip_setup.Box(tmp_path, tools)
    env_bin = str(box.python.parent)
    assert box.run("setup").returncode == 0
    box.python = box.venv / "bin" / "python"
    other = box.environment("other", tmp_path / "elsewhere").parent
    res = box.run("setup", PATH=os.pathsep.join((env_bin, str(other), box.env["PATH"])))
    assert res.returncode == 0, res.stdout + res.stderr
    assert [line.split()[1] for line in res.stdout.splitlines() if "is another copy" in line] \
        == [f"{other}/sledgehammer"]


def test_setup_ends_by_naming_what_makes_a_database_when_there_is_none(tmp_path, tools) -> None:
    box = pip_setup.Box(tmp_path, tools)
    assert "sledgehammer postgres use local" in box.run("setup").stdout.split("=== done ===")[1]
    (tmp_path / "secrets.env.gpg").write_text("")
    assert "Setup complete." in box.run("setup").stdout.split("=== done ===")[1]


def test_a_dry_run_and_an_unknown_argument_install_nothing(tmp_path, tools) -> None:
    box = pip_setup.Box(tmp_path, tools)
    res = box.run("setup", SLEDGE_DRYRUN="1")
    assert res.returncode == 0 and res.stdout.startswith("[dryrun] setup")
    res = box.run("setup", "--help")
    assert res.returncode != 0 and res.stderr.startswith("usage: sledgehammer setup")
    assert box.calls() == [] and not box.venv.exists()
