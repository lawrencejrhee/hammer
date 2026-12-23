# This file's own path: BASH_SOURCE in bash, the %x prompt escape in zsh
# (eval'd so bash never parses the zsh-only expansion).
if [ -n "${ZSH_VERSION:-}" ]; then
    eval '_sledge_src="${(%):-%x}"'
else
    _sledge_src="${BASH_SOURCE[0]}"
fi
_sledge_repo="$(CDPATH= cd -- "$(dirname -- "$_sledge_src")" && pwd)"
unset _sledge_src

if [ ! -f "$_sledge_repo/.venv/bin/activate" ]; then
    # AIRFLOW_HOME stays set after deactivate, which takes the command away.
    if [ "$(command -v sledgehammer)" -ef "${AIRFLOW_HOME:-/nonexistent}/.venv/bin/sledgehammer" ]; then
        echo "[sledge] no venv at $_sledge_repo/.venv. To make it, type:" >&2
    else
        echo "[sledge] no venv at $_sledge_repo/.venv. To make it, type, in a Python environment of your own:" >&2
        echo "         pip install -e $(printf %q "$_sledge_repo")" >&2
    fi
    echo "         cd $(printf %q "$_sledge_repo") && sledgehammer setup" >&2
    echo "         To use uv instead of pip, run scripts/uv_setup.sh there." >&2
    unset _sledge_repo
    return 1
fi

# Ensure uv and pg_config are on PATH, behind the venv activated next
export PATH="$HOME/pg_local/usr/bin:$HOME/.local/bin:$PATH"
# activate puts the PATH from before the last activation back, which would drop what came onto PATH since then.
if [ -n "${VIRTUAL_ENV:-}" ]; then
    _sledge_path="$(printf '%s\n' "$PATH" | command tr ':' '\n' |
                    OFF="$VIRTUAL_ENV/bin" command awk '$0 != ENVIRON["OFF"] && !seen[$0]++' | command paste -sd: -)"
    PATH="${_sledge_path:-$PATH}"
    unset _sledge_path _OLD_VIRTUAL_PATH VIRTUAL_ENV
fi
source "$_sledge_repo/.venv/bin/activate"
if [ -n "${VIRTUAL_ENV:-}" ] && [ ! "$VIRTUAL_ENV" -ef "$_sledge_repo/.venv" ]; then
    echo "[sledge] $_sledge_repo/.venv was made for ${VIRTUAL_ENV%/.venv}, so this folder was copied or" >&2
    echo "         renamed since. Delete that .venv and run setup again." >&2
    deactivate
    unset _sledge_repo
    return 1
fi
# The sledgehammer() that an older setup wrote into ~/.bashrc would run instead of this checkout's command.
case "$(typeset -f sledgehammer 2>/dev/null || :)" in *airflow-standalone-ldap.py*) unset -f sledgehammer ;; esac

# Set AIRFLOW_HOME to this checkout (Hammer root)
export AIRFLOW_HOME="$_sledge_repo"
unset _sledge_repo

# Source BWRC environment for EDA tools (VCS, Genus, Innovus, etc.)
if [ -f /tools/C/ee290-sp25/bwrc-env.sh ]; then
    source /tools/C/ee290-sp25/bwrc-env.sh
    echo "BWRC EDA environment sourced."
fi

# RHEL 9 workaround: Cadence tools need libnsl.so.1 (removed in RHEL 9)
if [ -f "$HOME/libnsl_local/usr/lib64/libnsl.so.1" ]; then
    export LD_LIBRARY_PATH="$HOME/libnsl_local/usr/lib64:${LD_LIBRARY_PATH:-}"
fi

echo "Virtual environment activated."
echo "AIRFLOW_HOME set to: $AIRFLOW_HOME"

_sledge_secrets() {
    case "${SLEDGE_SECRETS_FILE:-}" in
        '') printf '%s' "${AIRFLOW_HOME:-$PWD}/.sledgehammer/airflow-secrets.env.gpg" ;;
        "~/"*) printf '%s' "$HOME/${SLEDGE_SECRETS_FILE#"~/"}" ;;
        /*) printf '%s' "$SLEDGE_SECRETS_FILE" ;;
        *) printf '%s' "$PWD/$SLEDGE_SECRETS_FILE" ;;
    esac
}
_sledge_sum() { command cksum | command tr ' ' ':'; }
_sledge_file_sum() { command cat "$1" 2>/dev/null | _sledge_sum; }
# Whether this setting still has the value that was loaded for it.
_sledge_loaded() {
    case " ${SLEDGE_SECRETS_LOADED:-} " in *" $1=$({ command printenv "$1" || :; } | _sledge_sum) "*) return 0 ;; esac
    return 1
}
# Whether this terminal has other secrets than this file. With a connection that you set since, it keeps what it has.
_sledge_outdated() {
    [ -n "${SLEDGE_SECRETS_SUM:-}" ] && [ "$SLEDGE_SECRETS_SUM" != "$(_sledge_file_sum "$1")" ] || return 1
    [ -z "${AIRFLOW__DATABASE__SQL_ALCHEMY_CONN:-}" ] || _sledge_loaded AIRFLOW__DATABASE__SQL_ALCHEMY_CONN
}

# The commands read the file that is read here, also after a cd.
[ -z "${SLEDGE_SECRETS_FILE:-}" ] || [ ! -f "$(_sledge_secrets)" ] || export SLEDGE_SECRETS_FILE="$(_sledge_secrets)"
# Loaded secrets go when they are another checkout's, or when this checkout's have changed since.
if _sledge_outdated "$(_sledge_secrets)"; then
    while IFS= read -r _sledge_name; do
        _sledge_name="${_sledge_name%%=*}"
        ! _sledge_loaded "$_sledge_name" || unset "$_sledge_name"
    done <<_SLEDGE_EOF
$(printf '%s\n' "${SLEDGE_SECRETS_LOADED:-}" | command tr ' ' '\n')
_SLEDGE_EOF
    unset _sledge_name SLEDGE_SECRETS_SUM SLEDGE_SECRETS_FROM SLEDGE_SECRETS_FOR SLEDGE_SECRETS_LOADED
elif [ -n "${SLEDGE_SECRETS_SUM:-}" ]; then
    export SLEDGE_SECRETS_FROM="$(_sledge_secrets)" SLEDGE_SECRETS_FOR="$AIRFLOW_HOME"
fi

# Real DB/SMTP secrets (incl. HAMMER_PG_PASSWORD) are GPG-encrypted in
# .sledgehammer/airflow-secrets.env.gpg; airflow.cfg ships a blank conn. Decrypt
# once and export into the shell so airflow and studio reach Postgres without a
# separate step. No-op once loaded; a cancelled or failed decrypt is non-fatal.
_sledge_load_secrets() {
    [ -n "${AIRFLOW__DATABASE__SQL_ALCHEMY_CONN:-}" ] && return 0
    local _enc; _enc="$(_sledge_secrets)"
    [ -f "$_enc" ] || return 0
    echo "[sledge] loading secrets (enter your GPG passphrase if asked) ..." >&2
    local _line _k _v _sum _loaded="${SLEDGE_SECRETS_LOADED:-}"
    _sum="$(_sledge_file_sum "$_enc" || :)"
    while IFS= read -r _line || [ -n "$_line" ]; do
        case "$_line" in ''|\#*) continue ;; esac
        _line="${_line#export }"; _k="${_line%%=*}"; _v="${_line#*=}"
        _v="${_v%\"}"; _v="${_v#\"}"; _v="${_v%\'}"; _v="${_v#\'}"
        # What you had set to the same value yourself is not noted, so it stays.
        [ "$(command printenv "$_k" || :)" = "$_v" ] || _loaded="$_loaded $_k=$(printf '%s\n' "$_v" | _sledge_sum)"
        export "$_k=$_v"
    done < <(gpg --quiet --no-symkey-cache --decrypt "$_enc" 2>/dev/null)
    [ -z "$_loaded" ] ||
        export SLEDGE_SECRETS_SUM="$_sum" SLEDGE_SECRETS_FROM="$_enc" SLEDGE_SECRETS_FOR="$AIRFLOW_HOME" \
               SLEDGE_SECRETS_LOADED="${_loaded# }"
    [ -z "${AIRFLOW__DATABASE__SQL_ALCHEMY_CONN:-}" ] && \
        echo "[sledge] secrets not loaded (cancelled or wrong passphrase); rerun 'source venv.sh' to retry." >&2
    return 0
}

# Foreign OpenSSL guard. Conda envs (chipyard's included) ship their own
# libcrypto.so.3 that lacks symbols the system libldap needs (EVP_md2 on
# RHEL 9.7), which kills psycopg2 with "undefined symbol: EVP_md2". A
# chipyard/conda activation leaves its lib dir on LD_LIBRARY_PATH even after
# conda deactivate, so strip conda-shaped entries here.
if [ -n "${LD_LIBRARY_PATH:-}" ]; then
    _sledge_clean=""
    _sledge_dropped=""
    # One entry per line through a heredoc, not `for _p in $LD_LIBRARY_PATH`:
    # zsh does not word-split, so that loop saw the whole value as one entry
    # and a single conda dir dropped every other entry with it.
    while IFS= read -r _p; do
        case "$_p" in
            *[Cc]onda*|"${CONDA_PREFIX:-/nonexistent-conda}"/*)
                _sledge_dropped="$_sledge_dropped $_p" ;;
            *)
                _sledge_clean="${_sledge_clean:+$_sledge_clean:}$_p" ;;
        esac
    done <<_SLEDGE_EOF
$(printf '%s\n' "$LD_LIBRARY_PATH" | tr ':' '\n')
_SLEDGE_EOF
    if [ -n "$_sledge_dropped" ]; then
        export LD_LIBRARY_PATH="$_sledge_clean"
        echo "[sledge] removed conda entries from LD_LIBRARY_PATH (their libcrypto.so.3"
        echo "         breaks the system libldap, which breaks psycopg2):$_sledge_dropped"
    fi
    unset _sledge_clean _sledge_dropped _p
fi

# Preflight: if psycopg2 still cannot load, explain why in one screen instead
# of letting airflow die in a 30-line traceback ending at the real cause.
# A Hammer without Airflow needs no psycopg2.
if [ -x "$VIRTUAL_ENV/bin/airflow" ] && ! python3 -c "import psycopg2" >/dev/null 2>&1; then
    _sledge_err=$(python3 -c "import psycopg2" 2>&1 | tail -1)
    echo "[sledge] WARNING: psycopg2 cannot load; airflow and studio will fail." >&2
    echo "         $_sledge_err" >&2
    case "$_sledge_err" in
        *"undefined symbol"*|*libcrypto*|*libssl*|*libldap*)
            echo "         This is a library conflict: your environment loads a foreign" >&2
            echo "         OpenSSL ahead of the system one. Likely causes:" >&2
            [ -n "${CONDA_PREFIX:-}" ] &&                 echo "           - active conda env: $CONDA_PREFIX  (fix: conda deactivate, open a fresh shell)" >&2
            while IFS= read -r _p; do
                [ -n "$_p" ] && [ -e "$_p/libcrypto.so.3" ] &&                     echo "           - LD_LIBRARY_PATH entry shipping its own libcrypto.so.3: $_p" >&2
            done <<_SLEDGE_EOF
$(printf '%s\n' "${LD_LIBRARY_PATH:-}" | tr ':' '\n')
_SLEDGE_EOF
            unset _p
            _sledge_pg=$(ls "$VIRTUAL_ENV"/lib/python*/site-packages/psycopg2/_psycopg*.so 2>/dev/null | head -1)
            if [ -n "$_sledge_pg" ]; then
                _sledge_rp=$(readelf -d "$_sledge_pg" 2>/dev/null | grep -E "RPATH|RUNPATH" | grep -io "conda[^]]*")
                if [ -n "$_sledge_rp" ]; then
                    echo "           - psycopg2 itself was BUILT under conda: its binary carries" >&2
                    echo "             a conda RPATH ($_sledge_rp), so no shell cleanup can fix it." >&2
                    echo "             Rebuild it from a conda-free shell:" >&2
                    echo "                 conda deactivate   # repeat until (base) is gone too" >&2
                    echo "                 ./scripts/uv_setup.sh" >&2
                fi
            fi
            unset _sledge_pg _sledge_rp
            echo "         Fix: rerun from a clean login shell (no conda / chipyard env" >&2
            echo "         sourced), or remove the entries above from LD_LIBRARY_PATH." >&2
            ;;
    esac
    unset _sledge_err
fi

# Load them up front when a person sources this. Skipped without a tty (scripts,
# cron) so nothing blocks on a passphrase prompt; opt out with SLEDGE_NO_AUTO_SECRETS=1.
# The launcher skips its own decrypt when the conn is already set, so one prompt.
if [ -t 0 ] && [ -z "${SLEDGE_NO_AUTO_SECRETS:-}" ]; then
    if [ -n "${AIRFLOW__DATABASE__SQL_ALCHEMY_CONN:-}" ] && [ -f "$(_sledge_secrets)" ] &&
            ! _sledge_loaded AIRFLOW__DATABASE__SQL_ALCHEMY_CONN; then
        echo "[sledge] AIRFLOW__DATABASE__SQL_ALCHEMY_CONN was set here before, so the secrets are not loaded." >&2
        echo "         To load them, type this and source venv.sh again:" >&2
        echo "         unset AIRFLOW__DATABASE__SQL_ALCHEMY_CONN HAMMER_PG_PASSWORD" >&2
    fi
    _sledge_load_secrets
fi

# Bare `airflow` still loads them lazily in case the up-front step was skipped,
# then runs the real binary. Subprocesses use the real binary directly.
airflow() {
    if _sledge_outdated "${SLEDGE_SECRETS_FROM:-}"; then
        echo "[sledge] the secrets have changed since this terminal loaded them." >&2
        echo "         Load them again first, with: source $(printf %q "$SLEDGE_SECRETS_FOR/venv.sh")" >&2
        return 1
    fi
    _sledge_load_secrets
    command airflow "$@"
}
