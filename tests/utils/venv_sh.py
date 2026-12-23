"""Checkouts with the real venv.sh, and the terminals that source it."""
import os
import subprocess
from pathlib import Path
from typing import Dict

from tests.utils import fake_postgres

# uv's real activate script finds itself in bash and zsh; the stand-in bakes its path in.
ACTIVATE = 'export VIRTUAL_ENV="{venv}"\nexport PATH="$VIRTUAL_ENV/bin:$PATH"\n'
# Shows an "encrypted" file as it is.
GPG = '#!/bin/sh\nfor file; do :; done\ncat "$file"\n'


def checkout(folder: Path, with_venv: bool = True, secrets: str = "") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    # Without BWRC's own file of tools, which a BWRC machine has.
    text = (fake_postgres.REPO / "venv.sh").read_text().replace("\r\n", "\n").replace("/tools/C/", "/none/")
    (folder / "venv.sh").write_text(text)
    if with_venv:
        fake_postgres.executable(folder / ".venv" / "bin" / "activate", ACTIVATE.format(venv=folder / ".venv"))
    if secrets:
        fake_postgres.executable(folder / ".sledgehammer" / "airflow-secrets.env.gpg", secrets)
    return folder


def source(folder: Path, monkeypatch) -> None:
    """Make this process a terminal that sourced this checkout's venv.sh, which loaded its secrets."""
    out = subprocess.run(["bash", "-c", 'source "$0/venv.sh" > /dev/null && _sledge_load_secrets && env -0', folder],
                         stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, check=True).stdout
    become(dict(item.split("=", 1) for item in out.decode().split("\0") if item), monkeypatch)


def become(env: Dict[str, str], monkeypatch) -> None:
    """Give this process exactly this environment."""
    for name in set(os.environ) - set(env):
        monkeypatch.delenv(name)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
