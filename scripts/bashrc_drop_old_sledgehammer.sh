#!/usr/bin/env bash
# Remove from a bashrc what older uv_setup.sh versions wrote into it to run SledgeHammer without sourcing venv.sh:
# the sledgehammer() shell function and the PATH line of the class version. A marker line takes the place of the
# function, so an older checkout's setup does not add it back.
# Usage: bashrc_drop_old_sledgehammer.sh <rcfile>
set -euo pipefail
rc="${1:?usage: bashrc_drop_old_sledgehammer.sh <rcfile>}"
[ -f "$rc" ] || { echo "  none found"; exit 0; }

tmp="$(mktemp)"
trap 'rm -f "$tmp"' EXIT
if awk '
    BEGIN {
        lab = "# hammer-vlsi (SledgeHammer). Appended on purpose; see scripts/uv_setup.sh."
        retired = "# sledgehammer() shell function retired by scripts/uv_setup.sh; "
        marker = retired "source venv.sh instead"
    }
    held { held = 0
           if ($0 ~ /^export PATH="\$PATH:.*\/\.venv\/bin"$/) { dropped = 1; next }
           print lab }
    /^sledgehammer\(\) \{$/ { blk = $0; inblk = 1; next }
    inblk { blk = blk "\n" $0
            if ($0 == "}") { if (blk ~ /airflow-standalone-ldap\.py/) { dropped = 1; print marker } else print blk
                             inblk = 0 }
            next }
    $0 == lab { held = 1; next }
    $0 == retired "the command is ~/.local/bin/sledgehammer" { dropped = 1; print marker; next }
    { print }
    END { if (held) print lab; if (inblk) print blk; exit !dropped }
' "$rc" > "$tmp"; then
    bak="$rc.sledgehammer.bak"
    [ ! -e "$bak" ] || bak="$bak.$(date +%Y%m%d%H%M%S)"
    cp "$rc" "$bak"
    cat "$tmp" > "$rc"
    echo "  changed $rc (backup: $bak):"
    diff "$bak" "$rc" | sed -n 's/^[<>]/    &/p' || true
else
    echo "  none found in $rc"
fi
if grep -q '^sledgehammer() {$' "$rc"; then
    echo "  a different sledgehammer() is defined there; left alone, but it shadows the real command"
fi
