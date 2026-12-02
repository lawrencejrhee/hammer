import json
import os
from types import SimpleNamespace

import pytest

from hammer.drc.pegasus import PegasusDRC
from hammer.logging.test import HammerLoggingCaptureContext
from hammer.lvs.pegasus import PegasusLVS
from hammer.vlsi import CLIDriver

FAKE_PEGASUS = """\
#!/bin/sh
ctl=""
while [ $# -gt 0 ]; do
  [ "$1" = "-control" ] && ctl="$2"
  shift
done
(
  sleep 2
  sed -n -e 's/.*lvs_report_file "\\([^"]*\\)".*/\\1/p' \\
         -e 's/.*report_summary -[a-z]* "\\([^"]*\\)".*/\\1/p' "$ctl" |
    while read -r f; do
      echo "completed" > "$f.tmp"
      echo "#####  Run Result   :   MATCH" > "$f.cls"
      mv "$f.tmp" "$f"
    done
) >/dev/null 2>&1 &
exit 0
"""


@pytest.fixture(autouse=True)
def _one_rule_deck(tmp_path, monkeypatch):
    deck = tmp_path / "rules.pvl"
    deck.write_text("")
    monkeypatch.setattr(PegasusDRC, "get_drc_decks", lambda self: [SimpleNamespace(path=str(deck))])
    monkeypatch.setattr(PegasusLVS, "get_lvs_decks", lambda self: [SimpleNamespace(path=str(deck))])
    monkeypatch.delenv("HAMMER_PD_CACHE", raising=False)
    monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "0")


def _run(tmp_path, kind: str) -> object:
    pegasus = tmp_path / "pegasus"
    pegasus.write_text(FAKE_PEGASUS)
    pegasus.chmod(0o755)
    srun = tmp_path / "srun"
    srun.write_text('#!/bin/sh\nexec "$@"\n')
    srun.chmod(0o755)
    for name in ("top.gds", "top.v"):
        (tmp_path / name).write_text("")
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.submit.command": "slurm",
        "vlsi.submit.settings": [{"slurm": {"srun_binary": str(srun)}}],
        f"vlsi.core.{kind}_tool": f"hammer.{kind}.pegasus",
        f"{kind}.pegasus.pegasus_bin": str(pegasus),
        f"{kind}.inputs.top_module": "top",
        f"{kind}.inputs.layout_file": str(tmp_path / "top.gds"),
        "lvs.inputs.schematic_files": [str(tmp_path / "top.v")],
    }))
    with pytest.raises(SystemExit) as cm:
        CLIDriver().main(args=[kind, "-p", str(cfg), "-o", str(tmp_path / "output.json"),
                               "--obj_dir", str(tmp_path / "obj"), "--log", str(tmp_path / "log.txt")])
    return cm.value.code


@pytest.mark.parametrize("kind", ["drc", "lvs"])
def test_pegasus_results_written_just_after_srun_returns_pass_the_run(tmp_path, kind) -> None:
    with HammerLoggingCaptureContext() as c:
        assert _run(tmp_path, kind) == 0
    assert os.path.isfile(tmp_path / "obj" / f"{kind}-rundir" / f"top.{kind}_results")
    assert len([line for line in c.logs if "was not visible when the tool exited" in line]) == 1
    assert not c.log_contains("did not complete")
