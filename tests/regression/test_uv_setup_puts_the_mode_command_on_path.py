import os
import shutil
import subprocess
import sys

import pytest

from tests.utils import fake_postgres

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None,
                                reason="uv_setup.sh needs bash")

STUBS = {
    "home/pg_local/usr/bin/pg_config": "#!/bin/sh\necho 'PostgreSQL 16 (stub)'\n",
    "home/libnsl_local/usr/lib64/libnsl.so.1": "",
    "home/.bashrc": "",
    "bin/uv": '#!/bin/sh\n[ "$1" = --version ] && echo "uv 0.0.0 (stub)"\nexit 0\n',
    "checkout/tools/slang/slang": "#!/bin/sh\necho 'slang version 11.0.0 (stub)'\n",
    "checkout/.venv/bin/airflow": "#!/bin/sh\necho 3.1.8\n",
    "checkout/.venv/bin/sledgehammer": "#!/bin/sh\nexit 0\n",
    "checkout/.venv/bin/mode": "#!/bin/sh\necho hammer.shell\n",
}


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    return fake_postgres.system_tools(tmp_path_factory.mktemp("tools"))


def _setup(tmp_path, tools) -> str:
    scripts = [n for n in sorted(os.listdir(fake_postgres.REPO / "scripts"))
               if os.path.isfile(fake_postgres.REPO / "scripts" / n)]
    checkout = fake_postgres.checkout(tmp_path / "checkout", *scripts, venv=True, log=tmp_path / "calls.log")
    for rel, text in STUBS.items():
        fake_postgres.executable(tmp_path / rel, text)
    (checkout / ".venv" / "bin" / "activate").write_text(f'export PATH="{checkout}/.venv/bin:$PATH"\n')
    env = {"HOME": str(tmp_path / "home"), "USER": "alice", "TMPDIR": str(tmp_path),
           "PATH": os.pathsep.join((str(tmp_path / "bin"), tools)),
           "SLEDGE_NO_PLUGINS": "1", "SLEDGE_SECRETS_FILE": str(tmp_path / "secrets.env.gpg")}
    res = subprocess.run(["bash", str(checkout / "scripts" / "uv_setup.sh")], stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, timeout=120)
    assert res.returncode == 0, res.stdout
    return res.stdout


@pytest.mark.parametrize("before", ["nothing", "a removed checkout's link", "a pip --user copy"])
def test_mode_is_linked_next_to_sledgehammer(tmp_path, tools, before) -> None:
    link = tmp_path / "home" / ".local" / "bin" / "mode"
    link.parent.mkdir(parents=True)
    if before == "a removed checkout's link":
        link.symlink_to(tmp_path / "removed" / ".venv" / "bin" / "mode")
    elif before == "a pip --user copy":
        fake_postgres.executable(link, "#!/usr/bin/python3\nfrom hammer.shell.sledgehammer_cli import mode\n")
    out = _setup(tmp_path, tools)
    assert os.readlink(link) == str(tmp_path / "checkout" / ".venv" / "bin" / "mode")
    assert f"  {link} -> {tmp_path}/checkout/.venv/bin/mode" in out.splitlines()


def test_another_program_called_mode_stays(tmp_path, tools) -> None:
    mine = fake_postgres.executable(tmp_path / "home" / ".local" / "bin" / "mode", "#!/bin/sh\necho mine\n")
    out = _setup(tmp_path, tools)
    assert not mine.is_symlink() and mine.read_text() == "#!/bin/sh\necho mine\n"
    assert f"WARNING: {mine} is another program and stays; type sledgehammer mode set" in out
