import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from hammer.shell import sledgehammer_cli
from tests.utils import fake_postgres, pip_setup

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None,
                                reason="uv_setup.sh needs bash")


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    return fake_postgres.system_tools(tmp_path_factory.mktemp("tools"))


def _plugin(folder):
    """A plugin's folder that pip can install."""
    folder.mkdir(parents=True)
    (folder / "pyproject.toml").touch()
    return folder


def _setup(box, in_environment, in_venv="", **env):
    """What setup says about plugins, and the folders it installs from."""
    (box.flags / "plugins-env").write_text(in_environment + "\n")
    (box.flags / "plugins-venv").write_text(in_venv + "\n")
    res = box.run("setup", **env)
    assert res.returncode == 0, res.stdout + res.stderr
    said = res.stdout.split("=== hammer plugins", 1)[1].split("=== done")[0]
    return said, [call.split(" install -e ")[1] for call in box.calls("venv") if " install -e /" in call]


def test_a_plugin_installed_from_a_folder_goes_into_the_venv_too(tmp_path, tools) -> None:
    folder = _plugin(tmp_path / "my pdk" / "hammer-fake16-plugin")
    said, installed = _setup(pip_setup.Box(tmp_path, tools), f"hammer-fake16-plugin 1.0 {folder}")
    assert installed == [str(folder)] and "installing hammer-fake16-plugin" in said and "WARNING" not in said


def test_the_plugins_are_those_of_your_python_when_another_one_makes_the_venv(tmp_path, tools) -> None:
    folder = _plugin(tmp_path / "hammer-fake16-plugin")
    box = pip_setup.Box(tmp_path, tools)
    newer = box.environment("newer", box.checkout)
    said, installed = _setup(box, f"hammer-fake16-plugin 1.0 {folder}", BUILT_WITH=str(newer))
    assert installed == [str(folder)] and box.calls("newer -m venv") != []


@pytest.mark.parametrize("other_is_there", [True, False], ids=["another-project's", "one-that-was-moved"])
def test_a_plugin_that_the_venv_has_from_another_folder_becomes_yours(tmp_path, tools, other_is_there) -> None:
    mine, other = (tmp_path / project / "hammer-fake16-plugin" for project in ("mine", "other"))
    _plugin(mine)
    if other_is_there:
        _plugin(other)
    said, installed = _setup(pip_setup.Box(tmp_path, tools), f"hammer-fake16-plugin 1.0 {mine}",
                             f"hammer-fake16-plugin 1.0 {other}")
    assert installed == [str(mine)] and f".venv had hammer-fake16-plugin from {other}" in said


def test_the_same_folder_is_installed_again_for_what_it_requires_now(tmp_path, tools) -> None:
    folder = _plugin(tmp_path / "disk" / "hammer-fake16-plugin")
    (tmp_path / "pdk").symlink_to(folder)
    said, installed = _setup(pip_setup.Box(tmp_path, tools), f"hammer-fake16-plugin 1.0 {tmp_path}/pdk",
                             f"hammer-fake16-plugin 1.0 {folder}")
    assert installed == [f"{tmp_path}/pdk"] and "had" not in said


def test_a_plugin_next_to_the_checkout_that_you_have_too_is_installed_once(tmp_path, tools) -> None:
    folder = _plugin(tmp_path / "vlsi" / "hammer-fake16-plugin")
    said, installed = _setup(pip_setup.Box(tmp_path, tools), f"hammer-fake16-plugin 1.0 {folder}")
    assert installed == [str(folder)]


@pytest.fixture
def by_link(tmp_path, tools):
    """Setup was typed in "env", which gets its plugin afterwards, and is now typed as the command in .venv, in a shell
    whose python3 is another one, "shell"."""
    box = pip_setup.Box(tmp_path, tools)
    assert box.run("setup").returncode == 0
    box.log.unlink()
    box.python = box.venv / "bin" / "python"
    other = box.environment("shell", box.checkout)
    box.env["PATH"] = f"{other.parent}{os.pathsep}{box.env['PATH']}"
    (box.flags / "plugins-shell").write_text(f"hammer-fake16-plugin 1.0 {_plugin(tmp_path / 'shell' / 'plugin')}\n")
    return box, f"hammer-fake16-plugin 1.0 {_plugin(tmp_path / 'env' / 'plugin')}"


SOURCED = {"VIRTUAL_ENV": "{venv}", "PATH": "{venv}/bin:"}


def _filled(box, shell):
    shell = {name: value.format(venv=box.venv) for name, value in shell.items()}
    return {**shell, "PATH": shell.get("PATH", "") + box.env["PATH"]}


@pytest.mark.parametrize("shell", [{}, {"CONDA_DEFAULT_ENV": "base"}, SOURCED,
                                   {"CONDA_DEFAULT_ENV": "base", **SOURCED}],
                         ids=["none", "only-conda's-base", "the-checkout's-own", "the-checkout's-own-in-base"])
def test_with_no_environment_active_the_plugins_are_those_of_the_setup_before(by_link, shell) -> None:
    box, in_env = by_link
    said, installed = _setup(box, in_env, **_filled(box, shell))
    assert installed == [f"{box.tmp}/env/plugin"] and f"installing plugin, which {box.tmp}/env/bin/python has" in said


@pytest.mark.parametrize("shell", [{"VIRTUAL_ENV": "/some/env"}, {"CONDA_DEFAULT_ENV": "chip"},
                                   {"CONDA_DEFAULT_ENV": "chip", **SOURCED}],
                         ids=["venv", "conda", "conda-and-venv.sh-sourced"])
def test_the_environment_that_is_active_counts_from_then_on(by_link, shell) -> None:
    box, in_env = by_link
    assert _setup(box, in_env, **_filled(box, shell))[1] == [f"{box.tmp}/shell/plugin"]
    box.log.unlink()
    assert _setup(box, in_env)[1] == [f"{box.tmp}/shell/plugin"]


def test_one_without_plugins_does_not_count(by_link) -> None:
    box, in_env = by_link
    (box.flags / "plugins-shell").write_text("")
    assert _setup(box, in_env, VIRTUAL_ENV="/some/env")[1] == [f"{box.tmp}/env/plugin"]


def test_of_two_without_plugins_it_is_the_last_one(by_link) -> None:
    box, in_env = by_link
    plugins = box.flags / "plugins-shell"
    plugins.rename(box.tmp / "later")
    _setup(box, "", VIRTUAL_ENV="/some/env")
    (box.tmp / "later").rename(plugins)
    assert _setup(box, "")[1] == [f"{box.tmp}/shell/plugin"]


def test_a_venv_that_is_made_again_gets_them_too(by_link) -> None:
    box, in_env = by_link
    for name in ("python", "python3"):
        (box.venv / "bin" / name).unlink()
    box.python = box.environment("new", box.checkout)
    said, installed = _setup(box, in_env)
    assert box.calls("new -m venv --clear") and installed == [f"{box.tmp}/env/plugin"]


def test_a_venv_that_setup_has_not_made_keeps_its_own_plugins(by_link) -> None:
    box, in_env = by_link
    (box.venv / "plugins-from").unlink()
    said, installed = _setup(box, in_env, "hammer-fake16-plugin 1.0 /in/the/venv")
    assert installed == [] and "WARNING" not in said


@pytest.mark.parametrize("in_venv, has", [("", "none of it"), ("hammer-fake16-plugin 1.0", "1.0")])
def test_a_plugin_that_was_not_installed_from_a_folder_is_named(tmp_path, tools, in_venv, has) -> None:
    box = pip_setup.Box(tmp_path, tools)
    said, installed = _setup(box, "hammer-fake16-plugin 2.0", in_venv)
    assert f"WARNING: {box.python} has hammer-fake16-plugin 2.0;" in said and f"has {has}." in said
    assert installed == []


@pytest.mark.parametrize("folder", ["", "/an/emptied/one"], ids=["the-same-version", "a-folder-without-the-plugin"])
def test_nothing_is_said_when_the_venv_has_them_all(tmp_path, tools, folder) -> None:
    said, installed = _setup(pip_setup.Box(tmp_path, tools), f"hammer-fake16-plugin 1.0 {folder}",
                             "hammer-fake16-plugin 1.0 /somewhere")
    assert installed == [] and "WARNING" not in said and "installing" not in said


def _distribution(site, name, url=None, kind="dist-info") -> None:
    info = site / f"{name.replace('-', '_')}-1.0.{kind}"
    info.mkdir(parents=True)
    metadata = info / ("METADATA" if kind == "dist-info" else "PKG-INFO")
    metadata.write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n")
    if url:
        (info / "direct_url.json").write_text(json.dumps({"url": url}))


def _plugins_of(python) -> list:
    """The lines that uv_setup.sh reads about the plugins of this Python."""
    script = (fake_postgres.REPO / "scripts" / "uv_setup.sh").read_text().replace("\r\n", "\n")
    function = "_plugins_of() {" + script.split("\n_plugins_of() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
    res = subprocess.run(["bash", "-c", function + '_plugins_of "$1"', "_", str(python)], capture_output=True,
                         text=True, check=True)
    assert res.stderr == ""
    return sorted(line.rstrip() for line in res.stdout.splitlines())


def test_plugins_are_recognized_however_they_were_installed(tmp_path) -> None:
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(tmp_path / "env")], check=True)
    site = next((tmp_path / "env" / "lib").glob("python3*")) / "site-packages"
    _distribution(site, "hammer_fake16.plugin", "file:///my%20pdk/hammer-fake16-plugin")
    _distribution(site, "hammer-vlsi", "file:///h")
    _distribution(site, "hammer-git-plugins", "https://example.edu/plugins.git")
    _distribution(site, "hammer-wheel-plugin")
    # An editable install by setuptools also shows the egg-info in the plugin's src folder.
    _distribution(site, "hammer-src-plugin", "file:///pdk/src-plugin")
    _distribution(tmp_path / "src-plugin" / "src", "hammer-src-plugin", kind="egg-info")
    (site / "src-plugin.pth").write_text(f"{tmp_path}/src-plugin/src\n")
    assert _plugins_of(tmp_path / "env" / "bin" / "python") \
        == ["hammer-fake16-plugin 1.0 /my pdk/hammer-fake16-plugin", "hammer-git-plugins 1.0",
            "hammer-src-plugin 1.0 /pdk/src-plugin", "hammer-wheel-plugin 1.0"]


def test_a_python_that_is_too_old_to_tell_is_passed_over(tmp_path) -> None:
    old = fake_postgres.executable(tmp_path / "python3", "#!/bin/sh\necho 'no importlib.metadata' >&2\nexit 1\n")
    assert _plugins_of(old) == []


@pytest.mark.parametrize("variable", ["HOME", "PYTHONUSERBASE"])
def test_plugins_in_your_user_folder_count_while_python_looks_there(tmp_path, monkeypatch, variable) -> None:
    monkeypatch.delenv("PYTHONUSERBASE", raising=False)
    monkeypatch.delenv("PYTHONNOUSERSITE", raising=False)
    monkeypatch.setenv(variable, str(tmp_path))
    python = getattr(sys, "_base_executable", sys.executable)
    ask = "import site; print(site.getusersitepackages() if site.ENABLE_USER_SITE else '')"
    site = subprocess.run([python, "-c", ask], capture_output=True, text=True, check=True).stdout.strip()
    if not site.startswith(str(tmp_path)):
        pytest.skip("this Python looks at no packages of a user")
    _distribution(Path(site), "hammer-fake16-plugin", "file:///pdk/hammer-fake16-plugin")
    assert "hammer-fake16-plugin 1.0 /pdk/hammer-fake16-plugin" in _plugins_of(python)
    monkeypatch.setenv("PYTHONNOUSERSITE", "1")
    assert "hammer-fake16-plugin 1.0 /pdk/hammer-fake16-plugin" not in _plugins_of(python)


@pytest.mark.skipif(shutil.which("make") is None, reason="needs make")
@pytest.mark.parametrize("pip, command", [(True, "{python} -m pip install -e"),
                                          (None, "uv pip install --python {python} -e")], ids=["pip", "uv"])
def test_a_buildfile_that_fails_says_how_a_plugin_gets_into_the_venv(tmp_path, monkeypatch, capsys, pip,
                                                                    command) -> None:
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: pip)
    (tmp_path / "Makefile").write_text("buildfile:\n\tfalse\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HAMMER_DAGS_FOLDER", str(tmp_path / "dags"))
    monkeypatch.delenv("SLEDGE_DRYRUN", raising=False)
    assert sledgehammer_cli._cmd_buildfile([]) != 0
    err = capsys.readouterr().err
    assert os.path.dirname(os.path.dirname(sys.executable)) in err
    assert command.format(python=sys.executable) + " <the plugin's folder>\n" in err
