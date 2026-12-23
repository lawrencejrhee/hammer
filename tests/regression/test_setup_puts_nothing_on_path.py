import os
import shlex
import shutil
import subprocess
import sys

import pytest

from tests.utils import fake_postgres

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None,
                                reason="uv_setup.sh needs bash")

# As the real one does, uv puts a command for each Python that it installs into ~/.local/bin unless it is told not to.
# It cannot use the system's Python here.
UV = """#!/bin/sh
case "$*" in
    --version) echo "uv 0.0.0 (stub)" ;;
    "python install "*)
        [ "$UV_PYTHON_INSTALL_BIN" = 0 ] || { mkdir -p "$HOME/.local/bin" && touch "$HOME/.local/bin/python$3"; } ;;
    "venv --python /"*) exit 1 ;;
    "venv "*) mv "$HOME/../made by uv" .venv ;;
esac
"""
OURS = "#!/bin/sh\n# from hammer.shell.sledgehammer_cli import main\n"
STUBS = {
    "home/pg_local/usr/bin/pg_config": "#!/bin/sh\necho 'PostgreSQL 16 (stub)'\n",
    "home/libnsl_local/usr/lib64/libnsl.so.1": "",
    "my checkout/tools/slang/slang": "#!/bin/sh\necho 'slang version 11.0.0 (stub)'\n",
    "my checkout/.venv/bin/airflow": "#!/bin/sh\necho 3.1.8\n",
    "my checkout/.venv/bin/sledgehammer": "#!/bin/sh\nexit 0\n",
    "my checkout/.venv/bin/hammer-vlsi": "#!/bin/sh\necho 'usage: hammer-vlsi [-h]'\n",
}
MINE = "export A=1\n"
# What earlier setups added to ~/.bashrc: the usual one, and the class version for the checkout in its place.
USUAL_LINE = '\nexport PATH="$HOME/.local/bin:$HOME/pg_local/usr/bin:$PATH"\n'
CLASS_LINES = "\n# hammer-vlsi (SledgeHammer). Appended on purpose; see scripts/uv_setup.sh.\n" \
              'export PATH="$PATH:{}/.venv/bin"\n'


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    return fake_postgres.system_tools(tmp_path_factory.mktemp("tools"))


@pytest.fixture(params=["usual", "class", "pip"])
def setup(request, tmp_path, tools):
    """Runs uv_setup.sh, as the usual or the class version or as `sledgehammer setup` does, for an account whose
    ~/.bashrc has a line of its own."""
    scripts = [n for n in sorted(os.listdir(fake_postgres.REPO / "scripts"))
               if os.path.isfile(fake_postgres.REPO / "scripts" / n)]
    checkout = fake_postgres.checkout(tmp_path / "my checkout", *scripts, venv=True, log=tmp_path / "calls.log")
    for rel, text in STUBS.items():
        fake_postgres.executable(tmp_path / rel, text)
    (checkout / ".venv" / "bin" / "activate").write_text(
        f'export VIRTUAL_ENV="{checkout}/.venv" PATH="{checkout}/.venv/bin:$PATH"\n')
    (tmp_path / "home" / ".bashrc").write_text(MINE)
    env = {"HOME": str(tmp_path / "home"), "USER": "alice", "TMPDIR": str(tmp_path),
           "SLEDGE_NO_PLUGINS": "1", "SLEDGE_SECRETS_FILE": str(tmp_path / "secrets.env.gpg")}
    if request.param == "class":
        env["SLEDGE_LAB"] = "1"
    elif request.param == "pip":
        env["SLEDGE_SETUP_PYTHON"] = str(checkout / ".venv" / "bin" / "python")

    def run(*path, uv=True, works=True, **sourced):
        if uv:
            fake_postgres.executable(tmp_path / "bin" / "uv", UV)
        res = subprocess.run(["bash", str(checkout / "scripts" / "uv_setup.sh")], stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120,
                             env={**env, **sourced, "PATH": os.pathsep.join((*path, str(tmp_path / "bin"), tools))})
        assert (res.returncode == 0) == works, res.stdout
        return res.stdout
    run.way = request.param
    return run


def _files(folder):
    return {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def test_a_first_setup_changes_nothing_in_your_home_and_names_what_to_source(setup, tmp_path) -> None:
    checkout, home = tmp_path / "my checkout", _files(tmp_path / "home")
    if setup.way != "pip":
        (checkout / ".venv").rename(tmp_path / "made by uv")
    lines = [line.strip() for line in setup().split("=== done ===")[1].splitlines()]
    assert _files(tmp_path / "home") == home
    assert [shlex.split(line) for line in lines if line.startswith("source ")] == [["source", f"{checkout}/venv.sh"]]
    csh = [line[len("(in csh or tcsh: "):-1] for line in lines if line.startswith("(in csh or tcsh: ")]
    assert [shlex.split(line) for line in csh] == [["source", f"{checkout}/.venv/bin/activate.csh"]]


def test_what_earlier_setups_put_on_path_goes_whichever_checkout_it_is_for(setup, tmp_path) -> None:
    home, local_bin = tmp_path / "home", tmp_path / "home" / ".local" / "bin"
    local_bin.mkdir(parents=True)
    other = fake_postgres.executable(tmp_path / "other" / ".venv" / "bin" / "sledgehammer", OURS)
    (local_bin / "sledgehammer").symlink_to(other)
    (local_bin / "mode").symlink_to(tmp_path / "removed" / ".venv" / "bin" / "mode")
    before = MINE + USUAL_LINE + CLASS_LINES.format(tmp_path / "other")
    (home / ".bashrc").write_text(before)
    out = setup(str(local_bin))
    assert os.listdir(local_bin) == [] and other.exists() and "WARNING" not in out
    assert f"  removed {local_bin}/sledgehammer -> {other}" in out.splitlines()
    # Other programs may have come to rely on ~/.local/bin being on PATH.
    assert (home / ".bashrc").read_text() == MINE + USUAL_LINE + "\n"
    assert (home / ".bashrc.sledgehammer.bak").read_text() == before


@pytest.mark.parametrize("mode_is", ["a file", "a link into the .venv of a project of yours"])
def test_other_programs_of_these_names_stay(setup, tmp_path, mode_is) -> None:
    local_bin = tmp_path / "home" / ".local" / "bin"
    texts = {"mode": "#!/bin/sh\necho mine\n", "sledgehammer": "#!/usr/bin/python3\n# made by pip install --user\n"}
    for name, text in texts.items():
        fake_postgres.executable(local_bin / name, text)
    if mode_is != "a file":
        (tmp_path / "project" / ".venv" / "bin").mkdir(parents=True)
        (local_bin / "mode").rename(tmp_path / "project" / ".venv" / "bin" / "mode")
        (local_bin / "mode").symlink_to(tmp_path / "project" / ".venv" / "bin" / "mode")
    out = setup(str(local_bin))
    assert {name: (local_bin / name).read_text() for name in texts} == texts
    assert (f"WARNING: {local_bin}/sledgehammer is another copy" in out) == (setup.way != "class")


def test_copies_of_a_sourced_checkout_and_of_this_one_are_fine(setup, tmp_path) -> None:
    fake_postgres.executable(tmp_path / "my checkout" / "hammer" / "vlsi" / "__init__.py", "")
    fake_postgres.executable(tmp_path / "first" / "venv.sh", "")
    first = fake_postgres.executable(tmp_path / "first" / ".venv" / "bin" / "sledgehammer", OURS)
    python = fake_postgres.executable(tmp_path / "system" / "python3.11", "#!/bin/sh\n"
                                      f'[ "$1" = -I ] || echo "{tmp_path}/my checkout/hammer/vlsi/__init__.py"\n')
    local_bin = tmp_path / "home" / ".local" / "bin"
    fake_postgres.executable(local_bin / "sledgehammer", f"#!{python}\n")
    (tmp_path / "linked").mkdir()
    (tmp_path / "linked" / "sledgehammer").symlink_to(tmp_path / "my checkout" / ".venv" / "bin" / "sledgehammer")
    assert "WARNING" not in setup(str(first.parent), str(local_bin), str(tmp_path / "linked"))


@pytest.mark.parametrize("linked", [False, True], ids=["its own .venv", "a .venv on another disk"])
@pytest.mark.parametrize("has, pip", [("this one", True), ("this one", False), ("its own", True)])
def test_a_sourced_checkout_that_pip_put_this_one_into_gets_its_own_back(setup, tmp_path, linked, has, pip) -> None:
    if setup.way == "class":
        pytest.skip("the class version needs no pip install -e before it")
    fake_postgres.executable(tmp_path / "my checkout" / "hammer" / "vlsi" / "__init__.py", "")
    first = tmp_path / "the first"
    fake_postgres.executable(first / "venv.sh", "")
    if linked:
        (tmp_path / "disk").mkdir()
        (first / ".venv").symlink_to(tmp_path / "disk")
    fake_postgres.executable(first / ".venv" / "bin" / "sledgehammer", OURS)
    hammer = tmp_path / "my checkout" if has == "this one" else first
    python = fake_postgres.executable(first / ".venv" / "bin" / "python", "#!/bin/sh\n"
                                      f'case "$*" in *find_spec*) echo "{hammer}/hammer/vlsi/__init__.py" ;; '
                                      f'"-c import pip") exit {0 if pip else 1} ;; esac\n')
    out = setup(str(python.parent.resolve() if linked else python.parent), AIRFLOW_HOME=str(first))
    end = out.split("=== done ===")[1]
    assert "WARNING" not in out and ("NOTE: pip put this Hammer into" in end) == (has == "this one")
    if has == "this one":
        assert shlex.split(end.splitlines()[-1]) == (
            [str(python), "-m", "pip", "install", "-e", str(first)] if pip else
            ["uv", "pip", "install", "--python", str(python), "-e", str(first)])


def test_while_this_one_is_sourced_itself_there_is_nothing_to_give_back(setup, tmp_path) -> None:
    checkout = tmp_path / "my checkout"
    fake_postgres.executable(checkout / "venv.sh", "")
    vlsi = fake_postgres.executable(checkout / "hammer" / "vlsi" / "__init__.py", "")
    python = checkout / ".venv" / "bin" / "python"
    python.rename(python.with_name("stub"))
    fake_postgres.executable(python, f'#!/bin/sh\ncase "$*" in *find_spec*) echo "{vlsi}" ;; '
                                     f'*) exec "{python.with_name("stub")}" "$@" ;; esac\n')
    assert "NOTE" not in setup(str(python.parent), AIRFLOW_HOME=str(checkout))


def test_a_command_that_does_not_start_stops_the_setup(setup, tmp_path) -> None:
    command = "hammer-vlsi" if setup.way == "class" else "sledgehammer"
    fake_postgres.executable(tmp_path / "my checkout" / ".venv" / "bin" / command, "#!/bin/sh\nexit 1\n")
    assert "=== done ===" not in setup(works=False)


def test_what_cannot_be_changed_does_not_stop_the_setup(setup, tmp_path) -> None:
    if os.geteuid() == 0:
        pytest.skip("root can write to any file")
    rc, local_bin = tmp_path / "home" / ".bashrc", tmp_path / "home" / ".local" / "bin"
    rc.write_text(CLASS_LINES.format(tmp_path / "my checkout"))
    rc.chmod(0o444)
    local_bin.mkdir(parents=True)
    (local_bin / "mode").symlink_to(tmp_path / "removed" / ".venv" / "bin" / "mode")
    local_bin.chmod(0o555)
    try:
        out = setup()
    finally:
        local_bin.chmod(0o755)
    assert f"  could not change {rc}" in out.splitlines() and "=== done ===" in out


def test_uv_is_fetched_once_and_adds_nothing_to_your_shell_either(setup, tmp_path) -> None:
    if setup.way == "pip":
        pytest.skip("this way needs no uv")
    log = tmp_path / "uv.log"
    fake_postgres.executable(tmp_path / "bin" / "curl", "#!/bin/sh\ncat <<'EOF'\n"
                             f'echo "no_modify_path=$UV_NO_MODIFY_PATH" >> "{log}"\n'
                             'mkdir -p "$HOME/.local/bin"\n'
                             f"printf '%s' '{UV}' > \"$HOME/.local/bin/uv\"\n"
                             'chmod +x "$HOME/.local/bin/uv"\nEOF\n')
    setup(uv=False)
    setup(uv=False)
    assert log.read_text() == "no_modify_path=1\n"
