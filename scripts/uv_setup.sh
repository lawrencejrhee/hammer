#!/usr/bin/env bash
# From-scratch environment setup for Hammer + Airflow + Postgres under uv.
# Run from a fresh clone:  ./scripts/uv_setup.sh
#
# Profiles
#   (default)       The full SledgeHammer stack: Hammer, Airflow, the Postgres
#                   driver, sibling plugins. What the studio needs.
#   SLEDGE_LAB=1    Hammer only. No Airflow, no Postgres driver, no
#                   compiled extensions, no dev tooling, no prompts, and it
#                   prefers the system python over a downloaded one. For
#                   coursework where people run hammer-vlsi and nothing else.
#                   On a fresh VM this finishes in well under a minute.
#
# Knobs (either profile)
#   SLEDGE_NO_PLUGINS=1   skip the sibling hammer-*-plugin install loop
#   PYVER=3.11            python minor version the venv is built with
#   SLEDGE_SETUP_PYTHON=/path/to/python   build the venv with that python and pip, so neither uv nor a
#                         compiler is needed ('sledgehammer setup' sets it)
#   SLEDGE_SETUP_FROM=/path/to/python     also install the hammer plugins which that python has ('sledgehammer
#                         setup' names the one it was typed with); empty for the python of the setup before
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"
# The local Postgres step may install Postgres with conda, which the cleanup below takes off PATH.
_path_before_cleanup="${PATH:-}"

_lab="${SLEDGE_LAB:-}"
_py="${SLEDGE_SETUP_PYTHON:-}"
_from="${SLEDGE_SETUP_FROM-$_py}"
if [ -n "$_py" ]; then
    # pip counts a package that PYTHONPATH reaches as installed, and the PIP_ ones would install outside the venv.
    unset PYTHONPATH PYTHONHOME PIP_PREFIX PIP_TARGET PIP_ROOT
    export PIP_USER=0
    # pip makes an ordinary failure of a Ctrl-C, and some steps below go on after one.
    trap 'exit 130' INT
fi
# The caller's PATH and conda, kept before the cleanup below so the link step can spot other sledgehammer copies.
_caller_path="${PATH:-}"
_caller_conda_exe="${CONDA_EXE:-}"

# Sanitize the build environment. psycopg2 compiles from source
# here; whatever OpenSSL / libpq is on the linker path gets baked into the
# binaries as an RPATH, and a FOREIGN one (conda's, an active venv's, an env
# module's) then breaks the binary in every future shell -- e.g. conda's
# libcrypto lacks EVP_md2, so psycopg2 fails to import forever after. No later
# cleanup fixes an RPATH. So we neutralize the known offenders before building
# (uv builds the venv with its own standalone Python, so the result is clean),
# and -- as a catch-all for anything we did not anticipate -- verify at the end
# that psycopg2 actually imports.
#
# The lab profile compiles nothing, but the same stray environments can still
# shadow the python or the venv we are about to create, so it runs this too.
_strip_pathlike() {   # $1 = the ':'-list; $2.. = glob patterns of entries to drop
    local list="$1"; shift
    local out="" p pat drop; local IFS=:
    for p in $list; do
        drop=0
        for pat in "$@"; do case "$p" in $pat) drop=1; break ;; esac; done
        [ "$drop" = 0 ] && out="${out:+$out:}$p"
    done
    printf '%s' "$out"
}
_neutralized=""
# 1. conda / mamba / micromamba / miniforge / pixi -- the usual culprit
if [ -n "${CONDA_PREFIX:-}${CONDA_DEFAULT_ENV:-}${MAMBA_ROOT_PREFIX:-}${PIXI_PROJECT_ROOT:-}" ] \
   || printf '%s' "${PATH:-}" | grep -qiE 'conda|miniforge|mamba|pixi'; then
    _neutralized="$_neutralized conda/mamba/pixi"
    PATH="$(_strip_pathlike "$PATH" '*conda*' '*miniforge*' '*mamba*' '*pixi*')"; export PATH
    [ -n "${LD_LIBRARY_PATH:-}" ] && { LD_LIBRARY_PATH="$(_strip_pathlike "$LD_LIBRARY_PATH" '*conda*' '*miniforge*' '*mamba*' '*pixi*')"; export LD_LIBRARY_PATH; }
    unset CONDA_PREFIX CONDA_DEFAULT_ENV CONDA_SHLVL CONDA_PROMPT_MODIFIER \
          CONDA_EXE CONDA_PYTHON_EXE MAMBA_ROOT_PREFIX PIXI_PROJECT_ROOT 2>/dev/null || true
fi
# 2. an already-active pip/uv virtualenv would shadow the one we are about to build
if [ -n "${VIRTUAL_ENV:-}" ]; then
    _neutralized="$_neutralized venv($(basename "$VIRTUAL_ENV"))"
    PATH="$(_strip_pathlike "$PATH" "$VIRTUAL_ENV/bin")"; export PATH
    unset VIRTUAL_ENV 2>/dev/null || true
fi
# 3. an LD_PRELOAD injects a library into every build subprocess
[ -n "${LD_PRELOAD:-}" ] && { _neutralized="$_neutralized LD_PRELOAD"; unset LD_PRELOAD; }
if [ -n "$_neutralized" ]; then
    echo "note: neutralized for a clean build:$_neutralized"
fi
# 4. anything left on LD_LIBRARY_PATH that is not a system path (env modules,
#    spack, a hand-set lib dir) can still carry a foreign OpenSSL. We do not
#    strip it blindly (it may be intentional), but flag it so a later failure
#    has an obvious first thing to try.
if [ -z "$_lab" ] && [ -n "${LD_LIBRARY_PATH:-}" ] \
   && printf '%s' "$LD_LIBRARY_PATH" | tr ':' '\n' | grep -vqE '^(/usr/|/lib|/opt/dell|$)'; then
    echo "note: LD_LIBRARY_PATH has non-system entries below; if the build's psycopg2"
    echo "      check fails, 'unset LD_LIBRARY_PATH' and rerun:"
    printf '        %s\n' "$LD_LIBRARY_PATH"
fi

PG_LOCAL="$HOME/pg_local"
LIBNSL_LOCAL="$HOME/libnsl_local"
SECRETS_DIR="$REPO/.sledgehammer"
SECRETS_FILE="${SLEDGE_SECRETS_FILE:-$SECRETS_DIR/airflow-secrets.env.gpg}"
case "$SECRETS_FILE" in "~/"*) SECRETS_FILE="$HOME/${SECRETS_FILE#"~/"}" ;; esac
AIRFLOW_VERSION="${AIRFLOW_VERSION:-3.1.8}"
EDGE3_VERSION="${EDGE3_VERSION:-3.1.0}"
PYVER="${PYVER:-3.11}"
# Must match SLANG_VERSION in hammer/vlsi/rtl_check.py: the RTL fingerprint is a
# function of slang's AST JSON, and rtl_check refuses a version it was not pinned
# to rather than silently moving every stored hash.
SLANG_VERSION="${SLANG_VERSION:-11.0}"

step() { printf '\n=== %s ===\n' "$1"; }
_pip() { "$REPO/.venv/bin/python" -m pip --disable-pip-version-check "$@"; }
_install() { if [ -n "$_py" ]; then _pip install "$@"; else uv pip install "$@"; fi; }
# Debian's python has no ensurepip and a venv that uv made has no pip, so the pip of one of these Pythons fetches one.
_fetch_pip() {
    local wheels rc=1 from="$_py"; wheels="$(mktemp -d)"
    "$from" -m pip --version >/dev/null 2>&1 || from="${_from:-python3}"
    "$from" -m pip download -q --no-deps -d "$wheels" pip \
        && .venv/bin/python "$(echo "$wheels"/pip-*.whl)/pip" install -q "$wheels"/pip-*.whl && rc=0
    rm -rf "$wheels"
    return "$rc"
}
_imports() { "$1" -c "import $2" >/dev/null 2>&1; }
# "<name> <version> <its folder, if it was installed from one>" for each Hammer plugin that a python has, pip --user
# ones too. The first of a name is the one that the python uses.
_plugins_of() {
    "$1" -c '
import importlib.metadata, json, re, urllib.parse
seen = set()
for dist in importlib.metadata.distributions():
    name = re.sub("[-_.]+", "-", dist.metadata["Name"] or "").lower()
    if re.match("hammer-.*plugins?$", name) and name not in seen:
        seen.add(name)
        url = urllib.parse.urlsplit(json.loads(dist.read_text("direct_url.json") or "{}").get("url", ""))
        print(name, dist.version, urllib.parse.unquote(url.path) if url.scheme == "file" else "")
' 2>/dev/null || true
}
# The file of the hammer.vlsi that a python imports, a pip --user one too, but not the one in the current folder.
_hammer_of() {
    "$1" -E -c 'import sys; del sys.path[0]; import importlib.util as u; print(u.find_spec("hammer.vlsi").origin)' \
        2>/dev/null
}

if [ -n "$_lab" ]; then
    echo "profile: lab (SLEDGE_LAB=1): Hammer only, no Airflow / Postgres"
fi

# A checkout's first setup makes the lite stack its default; checkouts set up before keep the full one.
# With pip, the .venv can be there before the first setup.
if [ -z "$_lab" ] && [ ! -e ".venv${_py:+/bin/airflow}" ] && [ ! -e .sledgehammer ]; then
    mkdir -p .sledgehammer
    chmod 700 .sledgehammer
    printf '%s\n' "# sledgehammer starts the lite stack; set SLEDGE_LITE=0 here, or run 'sledgehammer full', for the full one." \
        "SLEDGE_LITE=1" > .sledgehammer/launch.env
    echo "new checkout: 'sledgehammer' will start the lite stack (scheduler, dag-processor and api-server, sized"
    echo "for a small VM); 'sledgehammer full' starts the full one. The default is in .sledgehammer/launch.env."
fi

if [ -z "$_py" ]; then
step "uv"
export PATH="$HOME/.local/bin:$PATH"
# venv.sh puts that folder on PATH as well, so uv's installer has no need to edit your shell startup files.
command -v uv >/dev/null 2>&1 || curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh
uv --version
fi

step "slang $SLANG_VERSION (RTL fingerprint)"
# hammer/vlsi/rtl_check.py shells out to this to fingerprint RTL: it hashes
# slang's own --ast-json output rather than a hand-rolled AST walk, so the tool
# itself is the dependency. Not a pip package -- pyslang exists but does not bind
# slang's ASTSerializer, so the CLI is the only way to reach it.
if [ -x "$REPO/tools/slang/slang" ] \
   && "$REPO/tools/slang/slang" --version 2>/dev/null | grep -q "$SLANG_VERSION"; then
    echo "already present: $("$REPO/tools/slang/slang" --version)"
else
    case "$(uname -s)/$(uname -m)" in
        Linux/x86_64)  _slang_asset="slang-linux-x86_64.tar.gz" ;;
        Darwin/arm64)  _slang_asset="slang-macos-arm64.tar.gz" ;;
        *)             _slang_asset="" ;;
    esac
    if [ -z "$_slang_asset" ]; then
        # No prebuilt asset for this platform (linux-arm64, intel macOS).
        echo "WARNING: no prebuilt slang for $(uname -s)/$(uname -m)."
        echo "         Install it yourself and point \$SLANG_BIN at it, e.g."
        echo "           conda install conda-forge::slang-verilog"
        echo "         or build from https://github.com/MikePopoloski/slang."
        echo "         Until then the RTL fingerprint falls back to a byte hash of the RTL"
        echo "         files and warns: comment and whitespace edits count as RTL changes."
    else
        mkdir -p "$REPO/tools/slang"
        _slang_url="https://github.com/MikePopoloski/slang/releases/download/v${SLANG_VERSION}/${_slang_asset}"
        if [ -n "$_py" ] && ! command -v curl >/dev/null 2>&1; then
            "$_py" -c 'import sys, urllib.request; urllib.request.urlretrieve(*sys.argv[1:])' \
                "$_slang_url" "$REPO/tools/slang/$_slang_asset"
        else
            curl -fsSL -o "$REPO/tools/slang/$_slang_asset" "$_slang_url"
        fi
        tar xzf "$REPO/tools/slang/$_slang_asset" -C "$REPO/tools/slang"
        rm -f "$REPO/tools/slang/$_slang_asset"
        chmod +x "$REPO/tools/slang/slang"
        "$REPO/tools/slang/slang" --version
    fi
fi

if [ -z "$_lab$_py" ]; then
step "pg_config (psycopg2 builds from source)"
if [ ! -x "$PG_LOCAL/usr/bin/pg_config" ]; then
    tmp="$(mktemp -d)"
    ( cd "$tmp"
      dnf download libpq-devel
      dnf download libpq
      mkdir -p "$PG_LOCAL"
      rpm2cpio libpq-devel-*x86_64.rpm | ( cd "$PG_LOCAL" && cpio -idmv )
      rpm2cpio libpq-[0-9]*x86_64.rpm  | ( cd "$PG_LOCAL" && cpio -idmv ) )
    ln -sf libpq.so.5 "$PG_LOCAL/usr/lib64/libpq.so"
    rm -rf "$tmp"
fi
export PATH="$PG_LOCAL/usr/bin:$PATH"
pg_config --version
fi

# The lab image ships libnsl system-wide (it is a Cadence runtime dependency
# the VM template installs), so this private copy is only for machines where
# you cannot dnf install.
if [ -z "$_lab" ] \
   && { [ -z "$_py" ] || { command -v dnf >/dev/null 2>&1 && [ ! -e /usr/lib64/libnsl.so.1 ]; }; }; then
step "libnsl (Cadence tools on RHEL 9)"
if [ ! -f "$LIBNSL_LOCAL/usr/lib64/libnsl.so.1" ]; then
    tmp="$(mktemp -d)"
    ( cd "$tmp" && dnf download libnsl && mkdir -p "$LIBNSL_LOCAL" \
      && rpm2cpio libnsl-*x86_64.rpm | ( cd "$LIBNSL_LOCAL" && cpio -idmv ) ) \
        || { _rc=$?; [ -n "$_py" ] || exit "$_rc"; }
    rm -rf "$tmp"
fi
if [ -n "$_py" ] && [ ! -e "$LIBNSL_LOCAL/usr/lib64/libnsl.so.1" ]; then
    echo "  not installed. Only Cadence tools need it; an administrator can add it with: dnf install libnsl"
else
    ls "$LIBNSL_LOCAL/usr/lib64/libnsl.so.1"
fi
fi

step "virtual environment + dependencies"
if [ -n "$_py" ]; then
    # Your plugins are in the Python that setup is typed with or, when no environment is active in this shell or the one
    # that is has no plugins, in the Python of the setup before.
    _before="$(cat .venv/plugins-from 2>/dev/null || true)"
    if [ -z "$_from" ] || { [ -z "$(_plugins_of "$_from")" ] && [ -n "$(_plugins_of "$_before")" ]; }; then
        _from="$_before"
    fi
    if [ -x .venv/bin/python ]; then
        _why=""
        .venv/bin/python -c 'import sys; sys.exit(not (3, 10) <= sys.version_info[:2] <= (3, 13))' \
            || _why="has $(.venv/bin/python -V 2>&1), which Airflow $AIRFLOW_VERSION does not run on"
        [ "$(. .venv/bin/activate 2>/dev/null && echo "$VIRTUAL_ENV")" -ef .venv ] \
            || _why="was made for another folder, or not with python -m venv"
        if [ -n "$_why" ]; then
            echo "ERROR: $REPO/.venv $_why." >&2
            echo "       Delete it, then type sledgehammer setup again. If that command is gone then, run this" >&2
            echo "       first, in a Python environment of your own: pip install -e $(printf %q "$REPO")" >&2
            exit 1
        fi
    else
        # venv takes no link as its folder, such as one to a bigger disk, and --clear empties the folder.
        _dir="$REPO/.venv" _clear=""
        if [ -L .venv ] && ! _dir="$(cd .venv 2>/dev/null && pwd -P)"; then
            echo "ERROR: $REPO/.venv is a link to $(readlink .venv), which is not a folder." >&2
            exit 1
        fi
        if [ -e "$_dir/pyvenv.cfg" ]; then
            _clear=--clear
        elif [ -n "$(ls -A "$_dir" 2>/dev/null)" ]; then
            echo "ERROR: $_dir has files in it but no Python environment, so setup leaves it alone." >&2
            echo "       Make .venv an empty folder, or a link to one, then run setup again." >&2
            exit 1
        fi
        # One that was cut short here, or was half emptied, would look finished to the next setup.
        trap 'find "${_dir:?}" -mindepth 1 -delete; exit 130' HUP INT TERM
        "$_py" -m venv $_clear "$_dir" >/dev/null 2>&1 || "$_py" -m venv $_clear --without-pip "$_dir"
        trap - HUP TERM
        trap 'exit 130' INT
    fi
    [ -z "$_from" ] || echo "$_from" > .venv/plugins-from
    _pip --version >/dev/null 2>&1 || .venv/bin/python -m ensurepip >/dev/null 2>&1 || _fetch_pip \
        || uv pip install --python "$REPO/.venv/bin/python" pip \
        || { echo "ERROR: $REPO/.venv has no pip, and $_py could not fetch one. Give that Python pip" >&2
             echo "       (python3-venv on Debian and Ubuntu), then run setup again." >&2
             exit 1; }
    _pip install -e .
    # ASAP7 needs gdstk or gdspy. gdspy has to be compiled, so .venv gets gdstk when your Python has either.
    if ! _imports .venv/bin/python gdstk && { _imports "$_from" gdstk || _imports "$_from" gdspy; }; then
        _pip install -e ".[asap7-gdstk]" \
            || echo "  WARNING: .venv did not get gdstk, without which sledgehammer makes no DAG for an ASAP7 design."
    fi
elif [ -n "$_lab" ]; then
    # home is NFS and the venv lives on the local /scratch disk. uv's cache
    # defaults to ~/.cache/uv (the NFS home), so hardlinking cache -> venv
    # crosses filesystems, fails, and warns "Failed to hardlink ... degraded
    # performance" on every file. Put the cache on the SAME disk as the venv so
    # the hardlinks succeed: fast and quiet, and it needs no per-file copy.
    export UV_CACHE_DIR="$REPO/.uv-cache"
    # Prefer the distro interpreter when the requested minor version is already
    # installed: it is patched by the distro rather than being one more private
    # copy nobody updates, and it saves a ~30 MB download per person. Fall back
    # to uv's standalone build when the system does not have it OR cannot run
    # (e.g. a pyenv shim that exists but exits non-zero) -- make the venv build
    # itself the test, not just "the file is executable".
    if [ ! -d .venv ]; then
        _syspy="$(command -v "python$PYVER" 2>/dev/null || true)"
        if [ -n "$_syspy" ] && uv venv --python "$_syspy"; then
            echo "  venv built on system interpreter $_syspy"
        else
            echo "  system python$PYVER absent or unusable; using uv's own build"
            UV_PYTHON_INSTALL_BIN=0 uv python install "$PYVER"
            uv venv --python "$PYVER"
        fi
    fi
    uv lock
    # --no-dev: pytest, pyright, tox, Sphinx and pylint are not needed to run a flow.
    uv sync --no-dev
else
    # Its command in ~/.local/bin would be the python3.11 of every terminal.
    UV_PYTHON_INSTALL_BIN=0 uv python install "$PYVER"
    [ -d .venv ] || uv venv --python "$PYVER"
    uv lock
    uv sync --group dev
fi

if [ -z "$_lab" ]; then
step "airflow $AIRFLOW_VERSION"
source .venv/bin/activate
PYTHON_VERSION="$(python3 -c 'import sys;print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
CONSTRAINT="https://raw.githubusercontent.com/apache/airflow/constraints-${AIRFLOW_VERSION}/constraints-${PYTHON_VERSION}.txt"
if [ -n "$_py" ]; then
_pip install "apache-airflow==${AIRFLOW_VERSION}" "asyncpg>=0.30.0,<1" \
    "apache-airflow-providers-edge3==${EDGE3_VERSION}" --constraint "$CONSTRAINT"
# A pip that was stopped after the files of this package and before its command counts it as installed.
[ -x .venv/bin/airflow ] || _pip install --force-reinstall --no-deps "apache-airflow-core==${AIRFLOW_VERSION}"
# The wheel brings its own libpq, so it needs no compiler or pg_config.
python3 -c "import psycopg2" 2>/dev/null || _pip install "psycopg2-binary>=2.9.11,<3" --constraint "$CONSTRAINT"
else
uv pip uninstall myst-parser mdit-py-plugins markdown-it-py >/dev/null 2>&1 || true
# Airflow 3 also opens an asyncpg engine on a Postgres metadata DB.
uv pip install "apache-airflow==${AIRFLOW_VERSION}" "asyncpg>=0.30.0,<1" --constraint "$CONSTRAINT"
# Edge worker support (constrained so it can't drag airflow to a newer release).
uv pip install "apache-airflow-providers-edge3==${EDGE3_VERSION}" --constraint "$CONSTRAINT"
# psycopg2 is not a base dependency (see pyproject.toml: it lives in the
# "cache" extra so a plain hammer install needs no compiler). The studio
# does need it, and needs it built here rather than as a wheel, so that the
# libraries sanitized above are the ones baked into it.
uv pip install "psycopg2==2.9.11" --no-binary psycopg2 --reinstall
fi
AIRFLOW_HOME="$(mktemp -d)" airflow version

step "verify the compiled build is clean (no foreign library baked in)"
# The real safety net: whatever environment we failed to strip above, a
# tainted psycopg2 shows up here as an import error. Fail loudly with the fix
# instead of leaving a broken venv that only breaks later, at first DB use.
if _pg_msg="$(python3 -c "import psycopg2" 2>&1)"; then
    echo "  psycopg2 imports clean"
else
    echo "ERROR: psycopg2 was built against a foreign library and cannot load:" >&2
    printf '%s\n' "$_pg_msg" | sed 's/^/  /' >&2
    echo "  This means an environment was active that put a foreign OpenSSL/libpq" >&2
    echo "  on the linker path. Check for a conda/venv/module/spack environment or" >&2
    echo "  a non-system LD_LIBRARY_PATH, clear it, and rerun this script." >&2
    exit 1
fi
python3 -c "import asyncpg" || { echo "ERROR: asyncpg is missing; Airflow 3 needs it for a Postgres metadata DB." >&2; exit 1; }

step "verify sledgehammer runs"
.venv/bin/sledgehammer --help >/dev/null
echo "  ok"
fi   # end of the default-profile-only Airflow / Postgres block

step "hammer plugins (editable, any that sit next to this checkout)"
# Tech/PDK plugins (techname*, mentor, etc.) are separate packages, not deps of
# hammer-vlsi, so `uv sync` never installs them. When this checkout lives
# inside a design tree (e.g. chipyard/vlsi/hammer), the plugins are siblings:
# install any that are present so a chipyard integration is ready without a
# manual pip step. A standalone hammer clone simply finds none. Skip with
# SLEDGE_NO_PLUGINS=1.
_checkout_in_venv() { [ "$(_hammer_of .venv/bin/python)" -ef hammer/vlsi/__init__.py ]; }
_hammer_version() { .venv/bin/python -I -c 'import importlib.metadata as m; print(m.version("hammer-vlsi"))'; }
_ours=""
if _checkout_in_venv; then _ours="$(_hammer_version)"; fi
_installed="|"
_install_plugin() {
    # One that is next to this checkout can be in your Python too.
    local folder; folder="$(cd "$1" && pwd -P)"
    case "$_installed" in *"|$folder|"*) return 0 ;; esac
    _installed="$_installed$folder|"
    echo "  installing $(basename "$1")${2:+, which $2 has}"
    _install -e "$1"
    # Its hammer-vlsi requirement can make the installer put a copy or a release of Hammer in this checkout's place.
    if [ -n "$_ours" ] && ! _checkout_in_venv; then
        _got="$(_hammer_version)"
        _install --no-deps -e .
        if [ "$_got" != "$_ours" ]; then
            echo "ERROR: $(basename "$1") does not accept this checkout's hammer-vlsi $_ours; installing it" >&2
            echo "       brought in $_got. Let its hammer-vlsi requirement allow $_ours, or set" >&2
            echo "       SLEDGE_NO_PLUGINS=1, then run setup again." >&2
            exit 1
        fi
    fi
}
if [ -z "${SLEDGE_NO_PLUGINS:-}" ]; then
    shopt -s nullglob
    _found_plugin=0
    for _plug in "$(dirname "$REPO")"/hammer-*-plugin*; do
        [ -f "$_plug/pyproject.toml" ] || [ -f "$_plug/setup.py" ] || continue
        _install_plugin "$_plug"
        _found_plugin=1
    done
    shopt -u nullglob
    if [ -n "$_py" ]; then
        # sledgehammer runs the stages in .venv, so your plugins go there too.
        _have="$(_plugins_of .venv/bin/python)"
        while read -r _name _version _plug; do
            [ -n "$_name" ] || continue
            _line="$(grep "^$_name " <<< "$_have" || true)"
            read -r _ _old _old_plug <<< "$_line"
            if [ -f "$_plug/pyproject.toml" ] || [ -f "$_plug/setup.py" ]; then
                # The same folder is installed again too, for what the plugin has come to require.
                [ -z "$_old_plug" ] || [ "$_old_plug" -ef "$_plug" ] || echo "  .venv had $_name from $_old_plug"
                _install_plugin "$_plug" "$_from" </dev/null
            elif [ "$_version" != "$_old" ]; then
                echo "  WARNING: $_from has $_name $_version;"
                echo "           .venv, where sledgehammer runs the stages, has ${_old:-none of it}."
                echo "           Install that one there as well, with:"
                echo "           $(printf %q "$REPO/.venv/bin/python") -m pip install ..."
            else
                continue
            fi
            _found_plugin=1
        done <<< "$(_plugins_of "$_from")"
    fi
    [ "$_found_plugin" = 0 ] && echo "  none found next to $(dirname "$REPO") (standalone checkout; nothing to do)"
else
    echo "  skipped (SLEDGE_NO_PLUGINS set)"
fi

if [ -n "$_lab" ]; then
step "verify hammer-vlsi runs"
# Judged by its OUTPUT: hammer-vlsi looks up hammer-shell-test by name, and when
# the venv's scripts are not on PATH it prints one line to stderr and exits 1
# before any usage, so the usage block is the proof that it ran.
# Judge the WHOLE output, not the first line. stderr is unbuffered and stdout is
# block-buffered on a pipe, so a stray warning could otherwise become "line 1"
# and fail a working install. grep for the usage line anywhere in the output.
_out="$(PATH="$REPO/.venv/bin:$PATH" hammer-vlsi -h 2>&1 || true)"
if printf '%s\n' "$_out" | grep -q '^usage: hammer-vlsi'; then
    echo "  ok: $(printf '%s\n' "$_out" | grep -m1 '^usage:')"
else
    echo "ERROR: hammer-vlsi did not print its usage block." >&2
    printf '  got: %s\n' "${_out:-<no output at all>}" >&2
    exit 1
fi

fi

step "remove what an earlier setup put on PATH"
for _name in sledgehammer mode; do
    _link="$HOME/.local/bin/$_name"
    _to="$(readlink "$_link" 2>/dev/null || true)"
    # Setup linked these to a checkout's .venv; any other file or link of that name is yours.
    case "$_to" in */.venv/bin/"$_name")
        if [ ! -e "$_link" ] || grep -q 'hammer\.shell' "$_link"; then
            rm "$_link" && echo "  removed $_link -> $_to"
        fi ;;
    esac
done
bash "$REPO/scripts/bashrc_drop_old_sledgehammer.sh" "$HOME/.bashrc" || echo "  could not change $HOME/.bashrc"
if [ -z "$_lab" ]; then
# Any other sledgehammer on the caller's PATH or in its conda, a Chipyard env's for example.
_self="$(readlink -f "$REPO/.venv/bin/sledgehammer")"
_seen="" _sourced=""
IFS=: read -ra _dirs <<< "$_caller_path${_caller_conda_exe:+:$(dirname "$_caller_conda_exe")}"
for _d in "${_dirs[@]}"; do
    [ -n "$_d" ] && [ -f "$_d/sledgehammer" ] && [ -x "$_d/sledgehammer" ] || continue
    # A checkout's own is on PATH while its venv.sh is sourced. Its .venv can be a link to another disk.
    _of="$_d/../.."
    [ ! "$_d" -ef "${AIRFLOW_HOME:-/nonexistent}/.venv/bin" ] || _of="$AIRFLOW_HOME"
    if [ -f "$_of/venv.sh" ]; then
        if [ ! "$_of" -ef . ] && [ "$(_hammer_of "$_d/python")" -ef hammer/vlsi/__init__.py ]; then
            _sourced="$(cd "$_of" && pwd)"
        fi
        continue
    fi
    # A copy installed from this checkout hands over to its venv. Its first line names the Python that it is for.
    _python="$(sed -n '1s|^#!\(/.*/python[0-9.]*\)$|\1|p' "$_d/sledgehammer")"
    [ "$(_hammer_of "${_python:-$_d/python}")" -ef hammer/vlsi/__init__.py ] && continue
    _r="$(readlink -f "$_d/sledgehammer")"
    case " $_seen " in *" $_r "*) continue ;; esac
    _seen="$_seen $_r"
    [ "$_r" = "$_self" ] && continue
    echo "  WARNING: $_d/sledgehammer is another copy, which runs in place of this one"
    echo "           wherever that folder comes first on PATH. If you do not need it, uninstall it there."
done
fi

if [ -z "$_lab" ]; then
step "local Postgres (Airflow's database and the cache)"
_local_pg=""
if [ -f "$SECRETS_FILE" ]; then
    echo "  skipped: $SECRETS_FILE already names a Postgres"
elif [ ! -t 0 ]; then
    echo "  no tty, skipping. Create one later: ./scripts/sledge-local-postgres.sh"
else
    read -rp "  set up a local Postgres for SledgeHammer now? [Y/n]: " DO_LOCAL_PG || { echo; DO_LOCAL_PG=n; }
    case "$DO_LOCAL_PG" in
        [nN]|[nN][oO])
            echo "  skipped. Create one later: sledgehammer postgres use local"
            ;;
        *)
            if PATH="$PATH:$_path_before_cleanup" "$REPO/scripts/sledge-local-postgres.sh" setup; then
                while IFS='=' read -r _k _v; do
                    case "$_k" in
                        SLEDGE_PG_DIR|SLEDGE_PG_HOST|SLEDGE_PG_PORT|SLEDGE_PG_USER|SLEDGE_PG_DB|SLEDGE_PG_PASSWORD_FILE) export "$_k=$_v" ;;
                    esac
                done < <("$REPO/scripts/sledge-local-postgres.sh" env)
                _local_pg=1
            else
                echo "  the local Postgres setup did not finish; the secrets step below asks which Postgres to use."
            fi
            ;;
    esac
fi
fi

if [ -z "$_lab" ]; then
step "secrets (committed airflow.cfg ships blank; create the encrypted env)"
# The command that makes them later, with a Postgres folder of your own, which another terminal does not know.
_use_local="sledgehammer postgres use local"
[ "${SLEDGE_PG_DIR:-$HOME/.sledgehammer/postgres}" = "$HOME/.sledgehammer/postgres" ] \
    || _use_local="env SLEDGE_PG_DIR=$(printf %q "$SLEDGE_PG_DIR") $_use_local"
_later="$_use_local"
[ -n "$_local_pg" ] || _later="$_later, or for a Postgres that you have: sledgehammer postgres configure"
if [ -f "$SECRETS_FILE" ]; then
    echo "already present: $SECRETS_FILE"
elif [ ! -t 0 ]; then
    # No terminal to answer a prompt from (a script, a provisioning hook, a CI
    # job). Do not fail the whole install at the last step; say what to do.
    echo "  no tty, skipping the secrets prompt. Airflow won't start until these exist."
    echo "  create them later: $_later"
else
    read -rp "  set up Postgres secrets now? [Y/n]: " DO_SECRETS || { echo; DO_SECRETS=n; }
    if [[ "$DO_SECRETS" == [nN] || "$DO_SECRETS" == [nN][oO] ]]; then
        echo "  skipped. Airflow won't start until these exist."
        echo "  create them later: $_later"
    elif ! PATH="$PATH:$_path_before_cleanup" "$REPO/scripts/sledge-secrets-create.sh"; then
        echo "  no secrets were made. Airflow won't start until these exist."
        echo "  create them later: $_later"
    else
        if [ -n "$_local_pg" ]; then
            # postgres.env beside the secrets is where studio and hammer-vlsi outside Airflow find this Postgres.
            SLEDGE_SECRETS_FILE="$SECRETS_FILE" "$REPO/.venv/bin/python" -I -c \
                'import sys; from hammer.shell import sledgehammer_postgres as p; sys.exit(p.write_local_target(sys.argv[1]))' \
                "${SLEDGE_PG_DIR:-$HOME/.sledgehammer/postgres}" \
                || echo "  to point studio and hammer-vlsi outside Airflow at it, run: sledgehammer postgres use local"
        fi
    fi
fi
fi

# What a setup without secrets still lacks, and the command for it.
_no_secrets() {
    if [ -n "$_local_pg" ]; then
        echo "Airflow and your own Postgres are installed, but the secrets that connect them are missing."
        echo "Make them with:"
        echo "    $_use_local"
    else
        echo "Airflow is installed but has no database yet. Make your own Postgres with:"
        echo "    $_use_local"
        echo "or name one that you have with:"
        echo "    sledgehammer postgres configure"
    fi
    echo "Then start the stack from any directory with:"
}

step "done"
_first="Type this first in every terminal, this one too:
    source $(printf %q "$REPO/venv.sh")
(in csh or tcsh: source $(printf %q "$REPO/.venv/bin/activate.csh"))"
if [ -n "$_lab" ]; then
cat <<EOF
Hammer is installed in $REPO/.venv.
$_first
Then check that it works with:
    hammer-vlsi -h
EOF
else
if [ -f "$SECRETS_FILE" ]; then
    echo "Setup complete. $_first"
    echo "Then start the stack from any directory with:"
else
    echo "$_first"
    _no_secrets
fi
cat <<EOF
    sledgehammer
(first launch runs the DB migrations automatically.) Register a design's DAG
once with 'sledgehammer buildfile' from its vlsi directory, then run flows there
with 'sledgehammer syn', 'sledgehammer par', ..., or from anywhere with
'sledgehammer syn -t <design>'.
EOF
if [ -n "$_sourced" ]; then
    _python="$_sourced/.venv/bin/python"
    if _imports "$_python" pip; then _back="$(printf %q "$_python") -m pip install"
    else _back="uv pip install --python $(printf %q "$_python")"; fi
    echo
    echo "NOTE: pip put this Hammer into $_sourced/.venv too, as that one is sourced here."
    echo "To give that one its own Hammer back, run:"
    echo "    $_back -e $(printf %q "$_sourced")"
fi
fi
