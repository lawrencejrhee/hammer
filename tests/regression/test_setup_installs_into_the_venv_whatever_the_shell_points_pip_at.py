import shutil
import sys

import pytest

from tests.utils import fake_postgres, pip_setup

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None,
                                reason="uv_setup.sh needs bash")


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    return fake_postgres.system_tools(tmp_path_factory.mktemp("tools"))


def test_what_the_shell_tells_python_and_pip_about_other_places_does_not_reach_them(tmp_path, tools) -> None:
    box = pip_setup.Box(tmp_path, tools)
    # PYTHONHOME set for this whole test would break the real python that starts the script.
    script = box.checkout / "scripts" / "uv_setup.sh"
    start = "set -euo pipefail\n"
    fake_postgres.executable(script, script.read_text().replace(start, start + "export PYTHONHOME=/h\n", 1))
    res = box.run("setup", PIP_USER="1", PIP_PREFIX="/p", PIP_TARGET="/t", PIP_ROOT="/r")
    assert res.returncode == 0, res.stdout + res.stderr
    assert any("apache-airflow==3.1.8" in c for c in box.calls("venv"))
    assert box.calls("outside") == []
