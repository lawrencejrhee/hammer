import shutil
import sys

import pytest

from tests.utils import fake_postgres, pip_setup

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None,
                                reason="uv_setup.sh needs bash")


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    return fake_postgres.system_tools(tmp_path_factory.mktemp("tools"))


def test_a_python_without_ensurepip_still_gets_a_working_venv(tmp_path, tools) -> None:
    box = pip_setup.Box(tmp_path, tools, "no-ensurepip")
    res = box.run("setup", PIP_USER="1")
    assert res.returncode == 0, res.stdout + res.stderr
    made, again, _, fetched = box.calls("env -m")
    assert (made, again) == (f"env -m venv {box.venv}", f"env -m venv --without-pip {box.venv}")
    assert fetched.startswith("env -m pip download -q --no-deps -d ") and fetched.endswith(" pip")
    assert not list(tmp_path.rglob("pip-*.whl"))
    assert any("apache-airflow==3.1.8" in c for c in box.calls("venv")) and box.calls("outside") == []


def test_when_another_python_makes_the_venv_the_pip_of_yours_will_do(tmp_path, tools) -> None:
    box = pip_setup.Box(tmp_path, tools, "no-ensurepip", "no-pip-newer")
    newer = box.environment("newer", box.checkout)
    res = box.run("setup", BUILT_WITH=str(newer))
    assert res.returncode == 0, res.stdout + res.stderr
    assert box.calls("newer -m venv") != [] and len(box.calls("env -m pip download")) == 1


def test_a_venv_made_without_pip_is_kept_and_given_pip(tmp_path, tools) -> None:
    box = pip_setup.Box(tmp_path, tools)
    box.made_venv()
    (box.flags / "pip").unlink()
    (box.venv / "mine").write_text("")
    res = box.run("setup")
    assert res.returncode == 0, res.stdout + res.stderr
    assert (box.venv / "mine").exists() and not any(" -m venv" in c for c in box.calls())
    assert "venv -m ensurepip" in box.calls("venv")


def test_uv_gives_the_venv_pip_when_no_python_can(tmp_path, tools) -> None:
    box = pip_setup.Box(tmp_path, tools, "no-ensurepip", "no-outside-pip")
    fake_postgres.executable(tmp_path / "bin" / "uv", f'#!/bin/sh\necho "uv $*" >> "{box.log}"\n'
                                                      f'touch "{box.flags}/pip"\n')
    res = box.run("setup")
    assert res.returncode == 0, res.stdout + res.stderr
    assert box.calls("uv") == [f"uv pip install --python {box.venv}/bin/python pip"]


def test_without_any_pip_it_stops_before_airflow_and_says_what_to_install(tmp_path, tools) -> None:
    box = pip_setup.Box(tmp_path, tools, "no-ensurepip", "no-outside-pip")
    res = box.run("setup")
    assert res.returncode != 0 and "python3-venv on Debian" in res.stderr
    assert not any("apache-airflow" in c for c in box.calls())
