"""A checkout, a stand-in python with its own venv and pip, and no uv, for tests of `sledgehammer setup`."""
import os
import subprocess
import sys
from pathlib import Path
from typing import Dict, List

from tests.utils import fake_postgres

CONSTRAINT = "https://raw.githubusercontent.com/apache/airflow/constraints-3.1.8/constraints-3.12.txt"

# Logs each call as "<who> <arguments>"; @FLAGS@ holds one empty file per thing that is so.
PYTHON = """#!/bin/sh
who="@WHO@"
flags="@FLAGS@"
echo "$who $*" | head -n 1 >> "@LOG@"
[ -z "$PYTHONPATH$PYTHONHOME" ] || echo "outside PYTHONPATH=$PYTHONPATH PYTHONHOME=$PYTHONHOME" >> "@LOG@"
case "$*" in *" install "*)
    [ "$PIP_USER$PIP_PREFIX$PIP_TARGET$PIP_ROOT" = 0 ] || echo "outside $(env | grep ^PIP_)" >> "@LOG@" ;;
esac
venv="@CHECKOUT@/.venv"
make_venv() {
    mkdir -p "$venv/bin"
    touch "$venv/pyvenv.cfg"
    for n in python python3; do
        [ -L "$venv/bin/$n" ] || { sed 's|^who=.*|who=venv|' "$0" > "$venv/bin/$n"; chmod +x "$venv/bin/$n"; }
    done
    echo "VIRTUAL_ENV=$venv; export VIRTUAL_ENV; PATH=\\"$venv/bin:\\$PATH\\"; export PATH" > "$venv/bin/activate"
}
stub() { printf '#!/bin/sh\\n%s\\n' "$2" > "$venv/bin/$1"; chmod +x "$venv/bin/$1"; }
outside_pip() {
    [ ! -e "$flags/no-outside-pip" ] && [ ! -e "$flags/no-pip-$who" ] || { echo "No module named pip" >&2; exit 1; }
}
# As the real one does, venv refuses a link as its folder, empties the folder with --clear, and otherwise leaves a
# python that is there, even as a dead link.
case "$*" in "-m venv "*)
    for folder; do :; done
    [ ! -L "$folder" ] || { echo "Error: Unable to create directory '$folder'" >&2; exit 1; }
    case "$*" in *" --clear "*)
        [ ! -e "$flags/stopped-while-emptying" ] || { rm "$venv/pyvenv.cfg"; kill $PPID; exit 1; }
        rm -rf "${venv:?}"/* ;;
    esac
    [ ! -e "$flags/stopped-in-venv" ] || { make_venv; rm "$venv/bin/activate"; kill $PPID; exit 1; }
    case "$*" in *" --without-pip "*) make_venv; exit 0 ;; esac
    [ ! -e "$flags/no-ensurepip" ] || { mkdir -p "$venv/bin"; touch "$venv/pyvenv.cfg"; exit 1; }
    make_venv
    touch "$flags/pip"
    exit 0 ;;
esac
case "$*" in
    "-m ensurepip") [ ! -e "$flags/no-ensurepip" ] || exit 1; touch "$flags/pip" ;;
    "-m pip --version") outside_pip ;;
    "-m pip download -q --no-deps -d "*" pip") outside_pip; touch "$7/pip-26.0-py3-none-any.whl" ;;
    *"/pip-26.0-py3-none-any.whl/pip install -q "*"/pip-26.0-py3-none-any.whl") touch "$flags/pip" ;;
    "-m pip "*)
        [ -e "$flags/pip" ] || { echo "No module named pip" >&2; exit 1; }
        case "$*" in
            *"install -e .") stub sledgehammer "exit 0" ;;
            *'install -e .[asap7-gdstk]')
                [ ! -e "$flags/stopped-in-gdstk" ] || { kill -INT $PPID; exit 1; }
                [ ! -e "$flags/no-gdstk-wheel" ] || exit 1 ;;
            *apache-airflow==*) [ -e "$flags/no-airflow-command" ] || stub airflow "echo 3.1.8" ;;
            *"--force-reinstall --no-deps apache-airflow-core=="*) stub airflow "echo 3.1.8" ;;
            *psycopg2-binary*) touch "$flags/psycopg2" ;;
        esac ;;
    "-c import psycopg2") [ -e "$flags/psycopg2" ] || exit 1 ;;
    "-c import gds"*) [ -e "$flags/$who-${2#import }" ] || exit 1 ;;
    *'find_spec("hammer.vlsi")'*) echo "@HAMMER@/hammer/vlsi/__init__.py" ;;
    *'version("hammer-vlsi")'*) echo 1.3.0.dev0 ;;
    *"sys.exit(not "*version_info*) [ ! -e "$flags/venv-python-3.9" ] || exit 1 ;;
    -V) [ -e "$flags/venv-python-3.9" ] && echo "Python 3.9.25" || echo "Python 3.12.3" ;;
    *version_info*) echo 3.12 ;;
    *urlretrieve*) cp "$flags/slang.tar.gz" "$4" ;;
    *'re.match("hammer-'*) cat "$flags/plugins-$who" 2>/dev/null ;;
esac
exit 0
"""

REFUSED_TOOLS = ("uv", "curl", "dnf", "gcc", "pg_config")
REFUSED = '#!/bin/sh\necho "{name} $*" >> "{log}"\necho "{name}: not allowed in this test" >&2\nexit 1\n'

# What a script starts with & ignores Ctrl-C, and a trap cannot change that, so setup gets the default back here.
RUN = """import os, signal, sys
from hammer.shell import sledgehammer_cli as cli
signal.signal(signal.SIGINT, signal.SIG_DFL)
cli.REPO = sys.argv.pop(1)
sys.executable = sys.argv.pop(1)
cli._setup_python = lambda: os.environ.pop("BUILT_WITH", sys.executable)
sys.argv[0] = "sledgehammer"
sys.exit(cli.main())
"""


class Box:
    """One checkout under test and what its setup ran."""

    def __init__(self, tmp_path: Path, tools: str, *flags: str) -> None:
        self.tmp = tmp_path
        self.log = tmp_path / "calls.log"
        self.flags = tmp_path / "flags"
        self.flags.mkdir()
        for flag in flags:
            (self.flags / flag).touch()
        scripts = [n for n in sorted(os.listdir(fake_postgres.REPO / "scripts"))
                   if os.path.isfile(fake_postgres.REPO / "scripts" / n)]
        self.checkout = fake_postgres.checkout(tmp_path / "vlsi" / "checkout", *scripts)
        self.venv = self.checkout / ".venv"
        fake_postgres.executable(self.checkout / "tools" / "slang" / "slang",
                                 "#!/bin/sh\necho 'slang version 11.0.0 (stub)'\n")
        (self.checkout / "hammer" / "vlsi").mkdir(parents=True)
        (self.checkout / "hammer" / "vlsi" / "__init__.py").write_text("")
        self.python = self.environment("env", self.checkout)
        for name in REFUSED_TOOLS:
            fake_postgres.executable(tmp_path / "bin" / name, REFUSED.format(name=name, log=self.log))
        self.home = tmp_path / "home"
        self.home.mkdir()
        # Setup fetches this library on a dnf system that lacks it, which few of these tests look at.
        self.libnsl = self.home / "libnsl_local" / "usr" / "lib64" / "libnsl.so.1"
        self.libnsl.parent.mkdir(parents=True)
        self.libnsl.write_text("")
        (self.home / ".bashrc").write_text("")
        self.env: Dict[str, str] = {
            "HOME": str(self.home), "USER": "alice", "TMPDIR": str(tmp_path),
            "PATH": os.pathsep.join((str(tmp_path / "env" / "bin"), str(tmp_path / "bin"), tools)),
            "SLEDGE_SECRETS_FILE": str(tmp_path / "secrets.env.gpg"), "PYTHONPATH": str(fake_postgres.REPO)}

    def environment(self, name: str, hammer: Path) -> Path:
        """The python of an environment that `pip install -e <hammer>` was run in."""
        text = PYTHON.replace("@FLAGS@", str(self.flags)).replace("@LOG@", str(self.log)) \
            .replace("@CHECKOUT@", str(self.checkout)).replace("@HAMMER@", str(hammer)).replace("@WHO@", name)
        fake_postgres.executable(self.tmp / name / "bin" / "sledgehammer", "#!/bin/sh\nexit 0\n")
        fake_postgres.executable(self.tmp / name / "bin" / "python3", text)
        return fake_postgres.executable(self.tmp / name / "bin" / "python", text)

    def made_venv(self) -> None:
        """A .venv in the checkout that a person made with python -m venv and installed Hammer in."""
        subprocess.run([str(self.python), "-m", "venv", str(self.venv)], check=True, env={"PATH": self.env["PATH"]})
        subprocess.run([str(self.venv / "bin" / "python"), "-m", "pip", "install", "-e", "."], check=True,
                       env={"PATH": self.env["PATH"], "PIP_USER": "0"})
        self.log.unlink()

    def run(self, *args: str, **env: str) -> "subprocess.CompletedProcess[str]":
        """Run `sledgehammer <args>` as the environment's own copy of this checkout does, without a terminal."""
        return subprocess.run([sys.executable, "-c", RUN, str(self.checkout), str(self.python), *args],
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120,
                              cwd=str(self.home), env={**self.env, "SLEDGE_DELEGATED": "1", **env})

    def calls(self, program: str = "") -> List[str]:
        return fake_postgres.calls(self.log, program)
