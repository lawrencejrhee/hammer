import shutil
import sys

import pytest

from tests.utils import fake_postgres, pip_setup

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None,
                                reason="uv_setup.sh needs bash")


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    return fake_postgres.system_tools(tmp_path_factory.mktemp("tools"))


def _asks_for_gdstk(box) -> bool:
    return any(c.endswith("install -e .[asap7-gdstk]") for c in box.calls("venv"))


@pytest.mark.parametrize("installed, brought", [(["env-gdstk"], True), (["env-gdspy"], True), ([], False),
                                                (["env-gdstk", "venv-gdstk"], False)],
                         ids=["gdstk", "gdspy", "neither", "the-venv-has-it"])
def test_gdstk_comes_along_when_your_python_has_a_package_for_gds_files(tmp_path, tools, installed, brought) -> None:
    box = pip_setup.Box(tmp_path, tools, *installed)
    res = box.run("setup")
    assert res.returncode == 0, res.stdout + res.stderr
    assert _asks_for_gdstk(box) == brought and "WARNING" not in res.stdout


def test_a_later_setup_in_a_shell_without_your_environment_brings_it_too(tmp_path, tools) -> None:
    box = pip_setup.Box(tmp_path, tools)
    assert box.run("setup").returncode == 0 and not _asks_for_gdstk(box)
    (box.flags / "env-gdspy").touch()
    box.python = box.venv / "bin" / "python"
    assert box.run("setup").returncode == 0 and _asks_for_gdstk(box)


def test_where_gdstk_does_not_install_setup_says_so_and_goes_on(tmp_path, tools) -> None:
    box = pip_setup.Box(tmp_path, tools, "env-gdstk", "no-gdstk-wheel")
    res = box.run("setup")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "WARNING: .venv did not get gdstk" in res.stdout
    assert any("apache-airflow==3.1.8" in c for c in box.calls("venv"))
