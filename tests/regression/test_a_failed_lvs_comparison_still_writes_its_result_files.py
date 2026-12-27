import json
import os
import shutil
import sys
from pathlib import Path
from typing import Dict, Tuple

import pytest

from hammer.vlsi import CLIDriver, HammerTool
from tests.utils import fake_postgres
from tests.utils.mode_project import DRIVER, Project, age

FILES = ("lvs-output.json", "lvs-output-full.json", "lvs-output-history.yml")
BANNER = "OVERALL COMPARISON RESULTS\n\n   #     {}     #\n"
CALIBRE = {result: {"lvs_results.rpt": BANNER.format(result)} for result in ("CORRECT", "INCORRECT", "NOT COMPARED")}
EXTRACTION = {"dummy.lvs_results": "L V S  R E P O R T\n"}
PEGASUS_MISMATCH = {**EXTRACTION, "dummy.lvs_results.cls": "##### Run Result : MISMATCH\n"}

LVS_DRIVER = DRIVER.replace('"run_par")', '"run_par", "run_lvs")').replace("CLIDriver().main()\n", f"""
from hammer.vlsi import HammerTool

def report(tool: HammerTool) -> bool:
    with open(os.path.join(tool.run_dir, "lvs_results.rpt"), "w") as f:
        f.write({BANNER!r}.format(os.environ["RESULT"]))
    return True

class Driver(CLIDriver):
    def get_extra_lvs_hooks(self):
        return [HammerTool.make_post_insertion_hook("get_ilms", report)]

Driver().main()
""")


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    for name in ("HAMMER_PD_CACHE", "HAMMER_AIRFLOW_DESIGN", "HAMMER_AIRFLOW_RUN_ID", "AIRFLOW_CTX_DAG_RUN_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "0")
    monkeypatch.setattr("hammer.vlsi.submit_command.OUTPUT_WAIT_SECONDS", 0.2)
    monkeypatch.setattr("hammer.vlsi.submit_command.OUTPUT_POLL_SECONDS", 0.1)


def _lvs(tmp_path: Path, reports: Dict[str, str], *flags: str) -> Tuple[int, Path]:
    """The exit code and the run folder of an LVS run that writes these reports."""
    def write(tool: HammerTool) -> bool:
        for name, text in reports.items():
            (Path(tool.run_dir) / name).write_text(text)
        return True

    class ReportingDriver(CLIDriver):
        def get_extra_lvs_hooks(self):
            return [HammerTool.make_post_insertion_hook("get_ilms", write)]
    for name in ("dummy.gds", "dummy.v"):
        (tmp_path / name).write_text("")
        age(tmp_path / name, 3600)
    (tmp_path / "config.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.lvs_tool": "hammer.lvs.mocklvs",
        "vlsi.inputs.hierarchical.config_source": "none",
        "lvs.inputs.top_module": "dummy",
        "lvs.inputs.layout_file": str(tmp_path / "dummy.gds"),
        "lvs.inputs.schematic_files": [str(tmp_path / "dummy.v")],
    }))
    with pytest.raises(SystemExit) as end:
        ReportingDriver().main(args=["lvs", "--dump-history", *flags, "-p", str(tmp_path / "config.json"), "-o",
                                     str(tmp_path / "out.json"), "--obj_dir", str(tmp_path / "obj"),
                                     "--log", str(tmp_path / "log.txt")])
    return end.value.code, tmp_path / "obj" / "lvs-rundir"


@pytest.mark.parametrize("reports, verdict", [
    (CALIBRE["INCORRECT"], "INCORRECT"),
    (CALIBRE["NOT COMPARED"], "NOT COMPARED"),
    (PEGASUS_MISMATCH, "INCORRECT"),
    (EXTRACTION, "NOT COMPARED"),
], ids=["calibre-incorrect", "calibre-not-compared", "pegasus-mismatch", "pegasus-not-compared"])
def test_a_failed_comparison_fails_and_leaves_the_files_of_a_good_run(tmp_path, capsys, reports, verdict) -> None:
    code, run_dir = _lvs(tmp_path, reports)
    assert code == 1
    assert f"LVS report verdict is {verdict}" in capsys.readouterr().out
    assert not (tmp_path / "out.json").exists()
    left = {name: (run_dir / name).read_text() for name in FILES}
    for name in FILES[:2]:
        assert (run_dir / name).stat().st_mtime < (tmp_path / "dummy.gds").stat().st_mtime
    record = json.loads((tmp_path / "obj" / "master_database.json").read_text())
    assert record["lvs.needsToRerun"] is True

    shutil.rmtree(tmp_path / "obj")
    assert _lvs(tmp_path, CALIBRE["CORRECT"]) == (0, run_dir)
    assert left == {name: (run_dir / name).read_text() for name in FILES}
    for name in FILES[:2]:
        assert (run_dir / name).stat().st_mtime >= (tmp_path / "dummy.gds").stat().st_mtime


def test_a_failed_comparison_replaces_the_files_of_another_user(tmp_path, monkeypatch) -> None:
    """Only the owner of a file may give it an old time."""
    code, run_dir = _lvs(tmp_path, CALIBRE["CORRECT"])
    theirs = set()
    for name in FILES:
        os.link(run_dir / name, tmp_path / name)
        theirs.add((tmp_path / name).stat().st_ino)
    set_time = os.utime

    def utime(path, *args, **kwargs):
        if os.stat(path).st_ino in theirs:
            raise PermissionError(1, "Operation not permitted", path)
        set_time(path, *args, **kwargs)
    monkeypatch.setattr(os, "utime", utime)
    assert _lvs(tmp_path, CALIBRE["INCORRECT"], "--force") == (1, run_dir)
    for name in FILES[:2]:
        assert (run_dir / name).stat().st_mtime < (tmp_path / "dummy.gds").stat().st_mtime
        assert not (run_dir / f"{name}.part").exists()


@pytest.mark.skipif(sys.platform == "win32" or shutil.which("make") is None, reason="needs make")
@pytest.mark.parametrize("block", ["", "-suba"], ids=["flat", "block"])
def test_make_runs_lvs_again_until_the_layout_matches(tmp_path, block) -> None:
    p = Project(tmp_path / "vlsi", "make", blocks=bool(block))
    fake_postgres.executable(p.root / "driver", LVS_DRIVER)
    with p.tools.open("a") as f:
        f.write("vlsi.core.lvs_tool: hammer.lvs.mocklvs\n")
    p.type("make buildfile", RESULT="")
    for _ in range(2):
        assert "make lvs failed" in p.type(f"make lvs{block} || echo make lvs failed", RESULT="INCORRECT")
    assert p.runs() == ["run_synthesis sledge", "run_par sledge", "run_lvs sledge", "run_lvs sledge"]
    full = p.obj / f"lvs{block or '-rundir'}" / "lvs-output-full.json"
    failed = full.read_text()
    for _ in range(2):
        p.type(f"make lvs{block}", RESULT="CORRECT")
    assert p.runs()[4:] == ["run_lvs sledge"]
    assert full.read_text() == failed
    assert os.path.getmtime(full) >= os.path.getmtime(p.root / "top.v")
