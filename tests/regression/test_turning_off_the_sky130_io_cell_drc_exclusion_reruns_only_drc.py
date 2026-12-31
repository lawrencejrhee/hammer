import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from hammer.vlsi import CLIDriver, HammerDriver, rtl_check

IO_EXCLUSION = "exclude_cell sky130_ef_io__*"


def _digest(paths, include_dirs=(), defines=(), top_module=None):
    data = b"".join(Path(p).read_bytes() for p in sorted(paths))
    return hashlib.sha256(data).hexdigest(), []


@pytest.fixture
def tool_runs(monkeypatch):
    monkeypatch.setattr(rtl_check, "digest_units", _digest)
    monkeypatch.setattr(rtl_check, "digest_files", _digest)
    for name in ("HAMMER_PD_CACHE", "HAMMER_AIRFLOW_DESIGN", "HAMMER_SUBSTEP_RESUME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "0")
    runs = []
    for name in ("run_synthesis", "run_par", "run_drc"):
        real = getattr(HammerDriver, name)

        def spy(self, *args, _real=real, _name=name, **kwargs):
            runs.append(_name)
            return _real(self, *args, **kwargs)
        monkeypatch.setattr(HammerDriver, name, spy)
    return runs


def _w(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _tlef() -> str:
    out = ["VERSION 5.8 ;", "UNITS", "  DATABASE MICRONS 1000 ;", "END UNITS", "MANUFACTURINGGRID 0.005 ;"]
    for name in ("nwell", "pwell"):
        out += [f"LAYER {name}", "  TYPE MASTERSLICE ;", f"END {name}"]
    for i, name in enumerate(("li1", "met1", "met2", "met3", "met4", "met5")):
        out += [f"LAYER {name}", "  TYPE ROUTING ;", f"  DIRECTION {('VERTICAL', 'HORIZONTAL')[i % 2]} ;",
                "  PITCH 0.46 ;", "  OFFSET 0.23 ;", "  WIDTH 0.17 ;", "  SPACINGTABLE",
                "    PARALLELRUNLENGTH 0.0000", "    WIDTH 0.0000 0.17 ;", f"END {name}"]
    return "\n".join(out + ["END LIBRARY", ""])


def _project(tmp_path: Path) -> Path:
    hd = tmp_path / "pdk" / "sky130A" / "libs.ref" / "sky130_fd_sc_hd"
    _w(hd / "lib" / "sky130_fd_sc_hd__tt_025C_1v80.lib", "library (sky130_fd_sc_hd__tt_025C_1v80) { }\n")
    _w(hd / "techlef" / "sky130_fd_sc_hd__nom.tlef", _tlef())
    _w(hd / "techlef" / "sky130_fd_sc_hd__min.tlef", _tlef())
    _w(hd / "cdl" / "sky130_fd_sc_hd.cdl", "* cells\n")
    _w(hd / "verilog" / "sky130_fd_sc_hd.v", "// cells\n")
    _w(hd / "verilog" / "primitives.v", "`default_nettype none\n")
    cds = tmp_path / "pdk" / "sky130_cds"
    _w(cds / "Sky130_DRC" / "sky130_rev_0.0_2.12.drc.pvl", "// deck\n")
    pegasus = _w(tmp_path / "bin" / "pegasus", f"""#!{sys.executable}
import re, sys
ctl = sys.argv[sys.argv.index("-control") + 1]
open("pegasus-runs.txt", "a").write(ctl + "\\n")
summary = re.search(r'report_summary -drc "([^"]+)"', open(ctl).read()).group(1)
open(summary, "w").write("summary\\n")
""")
    os.chmod(pegasus, 0o755)
    work = tmp_path / "project"
    _w(work / "src" / "chip_top.v", "module chip_top(input clk, input a, output b); assign b = a; endmodule\n")
    (work / "mock").mkdir()
    _w(work / "design.yml", json.dumps({
        "vlsi.core.technology": "hammer.technology.sky130",
        "technology.sky130.sky130A": str(tmp_path / "pdk" / "sky130A"),
        "technology.sky130.sky130_cds": str(cds),
        "vlsi.core.synthesis_tool": "hammer.synthesis.mocksynth",
        "synthesis.mocksynth.temp_folder": str(work / "mock"),
        "vlsi.core.par_tool": "hammer.par.nop",
        "vlsi.core.drc_tool": "hammer.drc.pegasus",
        "drc.pegasus.pegasus_bin": str(pegasus),
        "vlsi.inputs.hierarchical.config_source": "none",
        "vlsi.inputs.clocks": [{"name": "clk", "period": "20ns"}],
        "synthesis.inputs.top_module": "chip_top",
        "synthesis.inputs.input_files": ["src/chip_top.v"],
    }, indent=4))
    return work


def _hammer(args, work: Path, capsys) -> str:
    capsys.readouterr()
    with pytest.raises(SystemExit) as cm:
        CLIDriver().main(args=args + ["--log", str(work / "log.txt")])
    out = capsys.readouterr().out
    assert cm.value.code == 0, out
    return out


def _run_drc(work: Path, capsys, kit=None) -> dict:
    build = work / "build"
    projects = ["-p", str(work / "design.yml")]
    if kit is not None:
        projects += ["-p", str(_w(work / "kit.yml", f"drc.pegasus.exclude_io_cells: {kit}\n"))]
    out = {"syn": _hammer(projects + ["--obj_dir", str(build), "syn"], work, capsys)}
    _hammer(["-p", str(build / "syn-rundir" / "syn-output-full.json"), "-o", str(build / "par-input.json"),
             "--obj_dir", str(build), "syn-to-par"], work, capsys)
    out["par"] = _hammer(["-p", str(build / "par-input.json"), "--obj_dir", str(build), "par"], work, capsys)
    _hammer(["-p", str(build / "par-rundir" / "par-output-full.json"), "-o", str(build / "drc-input.json"),
             "--obj_dir", str(build), "par-to-drc"], work, capsys)
    out["drc"] = _hammer(["-p", str(build / "drc-input.json"), "--obj_dir", str(build), "drc"], work, capsys)
    out["ctl"] = (build / "drc-rundir" / "pegasusdrcctl").read_text().splitlines()
    return out


def _forget_the_setting(work: Path) -> None:
    master = work / "build" / "master_database.json"
    db = json.loads(master.read_text())
    db.pop("drc.pegasus.exclude_io_cells", None)
    master.write_text(json.dumps(db, indent=4, sort_keys=True))


def test_turning_off_the_sky130_io_cell_drc_exclusion_reruns_only_drc(tmp_path, tool_runs, capsys,
                                                                       monkeypatch) -> None:
    work = _project(tmp_path)
    monkeypatch.chdir(work)
    first = _run_drc(work, capsys)
    assert tool_runs == ["run_synthesis", "run_par", "run_drc"]
    assert IO_EXCLUSION not in first["ctl"]
    _forget_the_setting(work)
    for kit, excluded in (("true", True), ("false", False)):
        tool_runs.clear()
        out = _run_drc(work, capsys, kit)
        assert "Database unchanged, can skip syn" in out["syn"]
        assert "Database unchanged, can skip par" in out["par"]
        assert "Database changed, stages affected are {'drc'}" in out["drc"]
        assert tool_runs == ["run_drc"]
        assert [line for line in out["ctl"] if "sky130_ef_io" in line] == ([IO_EXCLUSION] if excluded else [])
    assert len((work / "build" / "drc-rundir" / "pegasus-runs.txt").read_text().splitlines()) == 3
