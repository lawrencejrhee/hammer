import os
import re
import shutil
import subprocess
import sys

import pytest

from tests.utils import fake_postgres

LAST_RELEASE = (1, 2, 0)


def _version(name: str) -> str:
    text = (fake_postgres.REPO / name).read_text().replace("\r\n", "\n")
    found = re.search(r'^name = "hammer-vlsi"\n(?:#.*\n)*version = "([^"]+)"$', text, re.M)
    assert found, name
    return found.group(1)


def test_the_checkouts_version_meets_a_requirement_for_hammer_1_x() -> None:
    parts = tuple(int(n) for n in re.findall(r"\d+", _version("pyproject.toml"))[:3])
    assert LAST_RELEASE < parts < (2, 0, 0)


def test_the_lock_file_names_the_same_version() -> None:
    assert _version("uv.lock") == _version("pyproject.toml")


# The venv has the checkout until the plugin brings another Hammer, whose version is in the file @BROUGHT@.
PYTHON = """#!/bin/sh
echo "python $*" >> "@LOG@"
case "$*" in
    *" install -e @PLUGIN@") [ ! -e "@BRINGS@" ] || cp "@BRINGS@" "@BROUGHT@" ;;
    *" install --no-deps -e .") rm -f "@BROUGHT@" ;;
    *'find_spec("hammer.vlsi")'*)
        [ -e "@BROUGHT@" ] && where=/site-packages || where="@CHECKOUT@"
        echo "$where/hammer/vlsi/__init__.py" ;;
    *'version("hammer-vlsi")'*) cat "@BROUGHT@" 2>/dev/null || echo 1.3.0.dev0 ;;
esac
exit 0
"""


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    return fake_postgres.system_tools(tmp_path_factory.mktemp("tools"))


@pytest.fixture(params=["uv", "pip"])
def setup(tmp_path, tools, request):
    """Runs setup beside a plugin that brings this version of Hammer; returns the result and the installs it made."""
    plugin = tmp_path / "vlsi" / "hammer-fake16-plugin"
    plugin.mkdir(parents=True)
    (plugin / "pyproject.toml").write_text("")
    checkout = fake_postgres.checkout(tmp_path / "vlsi" / "hammer", "uv_setup.sh")
    (checkout / "hammer" / "vlsi").mkdir(parents=True)
    (checkout / "hammer" / "vlsi" / "__init__.py").write_text("")
    fake_postgres.executable(checkout / "tools" / "slang" / "slang", "#!/bin/sh\necho 'slang version 11.0.0 (stub)'\n")
    text = PYTHON
    for name, value in (("LOG", tmp_path / "calls.log"), ("PLUGIN", plugin), ("BRINGS", tmp_path / "brings"),
                        ("BROUGHT", tmp_path / "brought"), ("CHECKOUT", checkout)):
        text = text.replace(f"@{name}@", str(value))
    for name in ("python", "python3"):
        fake_postgres.executable(checkout / ".venv" / "bin" / name, text)
    (checkout / ".venv" / "bin" / "activate").write_text(f'VIRTUAL_ENV="{checkout}/.venv"\n')
    fake_postgres.executable(checkout / ".venv" / "bin" / "hammer-vlsi", "#!/bin/sh\necho 'usage: hammer-vlsi'\n")
    fake_postgres.executable(tmp_path / "bin" / "uv", f'#!/bin/sh\nexec "{checkout}/.venv/bin/python" uv "$@"\n'
                             if request.param == "uv" else "#!/bin/sh\necho 'uv ran' >&2\nexit 1\n")
    (tmp_path / "home").mkdir()
    env = {"HOME": str(tmp_path / "home"), "USER": "alice", "TMPDIR": str(tmp_path), "SLEDGE_LAB": "1",
           "PATH": os.pathsep.join((str(tmp_path / "bin"), tools))}
    if request.param == "pip":
        env["SLEDGE_SETUP_PYTHON"] = str(checkout / ".venv" / "bin" / "python")
    install = "python uv pip" if request.param == "uv" else "python -m pip --disable-pip-version-check"

    def run(brings=None, already=None):
        for name, version in (("brings", brings), ("brought", already)):
            if version:
                (tmp_path / name).write_text(f"{version}\n")
        res = subprocess.run(["bash", str(checkout / "scripts" / "uv_setup.sh")], stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, env=env, timeout=120)
        calls = [c.replace(str(plugin), "PLUGIN") for c in fake_postgres.calls(tmp_path / "calls.log", install)]
        last = [c[len(install) + 1:] for c in calls if c.endswith(("install -e PLUGIN", "install --no-deps -e ."))]
        return res, last
    return run


def test_a_plugin_that_accepts_the_checkout_is_only_installed(setup) -> None:
    res, installs = setup()
    assert res.returncode == 0, res.stdout + res.stderr
    assert installs == ["install -e PLUGIN"]


def test_a_released_hammer_is_taken_out_again_and_the_plugin_that_brought_it_is_named(setup) -> None:
    res, installs = setup(brings="1.2.0")
    assert res.returncode != 0
    assert "hammer-fake16-plugin does not accept this checkout's hammer-vlsi 1.3.0.dev0" in res.stderr
    assert "brought in 1.2.0" in res.stderr
    assert installs == ["install -e PLUGIN", "install --no-deps -e ."]


def test_a_copy_of_the_checkout_is_replaced_by_the_checkout_itself(setup) -> None:
    res, installs = setup(brings="1.3.0.dev0")
    assert res.returncode == 0, res.stdout + res.stderr
    assert installs == ["install -e PLUGIN", "install --no-deps -e ."]


def test_a_venv_with_a_copy_of_hammer_from_the_start_is_left_that_way(setup) -> None:
    res, installs = setup(already="1.3.0.dev0")
    assert res.returncode == 0, res.stdout + res.stderr
    assert installs == ["install -e PLUGIN"]
