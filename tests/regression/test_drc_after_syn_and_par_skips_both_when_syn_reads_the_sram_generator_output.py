import hashlib
import json
import shutil
from pathlib import Path

import pytest

from hammer.vlsi import CLIDriver, HammerDriver, rtl_check


def _content_digest(paths, include_dirs=(), defines=(), top_module=None):
    return hashlib.sha256(b"".join(Path(p).read_bytes() for p in sorted(paths))).hexdigest(), []


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(rtl_check, "digest_units", _content_digest)
    monkeypatch.setattr(rtl_check, "digest_files", _content_digest)
    for name in ("HAMMER_PD_CACHE", "HAMMER_AIRFLOW_DESIGN", "HAMMER_AIRFLOW_RUN_ID", "AIRFLOW_CTX_DAG_RUN_ID",
                 "HAMMER_SUBSTEP_RESUME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HAMMER_DB_CHECKPOINTS", "0")
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def tool_runs(monkeypatch):
    runs = []
    for name in ("run_synthesis", "run_par", "run_drc"):
        real = getattr(HammerDriver, name)

        def spy(self, *args, _real=real, _name=name, **kwargs):
            runs.append(_name)
            return _real(self, *args, **kwargs)
        monkeypatch.setattr(HammerDriver, name, spy)
    return runs


class Course:
    """A course project run as the generated DAG runs it, with syn reading the SRAM generator's output."""

    def __init__(self, tmp_path: Path, capsys) -> None:
        self.tmp = tmp_path
        self.obj = tmp_path / "build"
        self.capsys = capsys
        (tmp_path / "src").mkdir()
        (tmp_path / "mock").mkdir()
        (tmp_path / "src" / "top.v").write_text("module riscv_top(input clk, input a, output b); assign b = a; endmodule\n")
        (tmp_path / "sram-cache.json").write_text(json.dumps([
            {"depth": 64, "width": 32, "name": "SRAM1RW64x32", "family": "1rw", "mask": False, "vt": "SVT", "mux": 1}]))
        (tmp_path / "tech.yml").write_text(
            'vlsi.core.technology: hammer.technology.nop\n'
            'vlsi.core.sram_generator_tool: hammer.sram_generator.mocksram_generator\n'
            'vlsi.core.synthesis_tool: hammer.synthesis.mocksynth\n'
            'vlsi.core.par_tool: hammer.par.nop\n'
            'vlsi.core.drc_tool: hammer.drc.mockdrc\n'
            'vlsi.inputs.hierarchical.config_source: none\n'
            f'synthesis.mocksynth.temp_folder: "{tmp_path / "mock"}"\n'
            f'vlsi.inputs.sram_parameters: "{tmp_path / "sram-cache.json"}"\n'
            'vlsi.inputs.sram_parameters_meta: ["transclude", "json2list"]\n'
            'vlsi.inputs.mmmc_corners: [{name: "ss", type: "setup", voltage: "1.60 V", temp: "100 C"}]\n')
        (tmp_path / "syn.yml").write_text(
            'vlsi.inputs.clocks: [{name: "clk", period: "20ns"}]\n'
            'synthesis.inputs:\n  top_module: "riscv_top"\n  input_files: ["src/top.v"]\n')
        self.hammer("sram_generator", "tech.yml", "syn.yml")
        shutil.copy(tmp_path / "output.json", self.obj / "sram_generator-output.json")
        self.project = ["tech.yml", str(self.obj / "sram_generator-output.json"), "syn.yml"]

    def hammer(self, action: str, *configs: str, output: str = "output.json") -> str:
        args = [action] + [arg for c in configs for arg in ("-p", c)]
        self.capsys.readouterr()
        with pytest.raises(SystemExit) as cm:
            CLIDriver().main(args=args + ["-o", output, "--obj_dir", str(self.obj), "--log", "log.txt"])
        out = self.capsys.readouterr().out
        assert cm.value.code == 0, out
        return out

    def run(self, *stages: str) -> str:
        out = self.hammer("syn", *self.project)
        out += self.hammer("syn-to-par", str(self.obj / "syn-rundir" / "syn-output-full.json"),
                           output=str(self.obj / "par-input.json"))
        out += self.hammer("par", str(self.obj / "par-input.json"))
        if "drc" in stages:
            out += self.hammer("par-to-drc", str(self.obj / "par-rundir" / "par-output-full.json"),
                               output=str(self.obj / "drc-input.json"))
            out += self.hammer("drc", str(self.obj / "drc-input.json"))
        return out


def test_drc_after_syn_and_par_skips_both(tmp_path, capsys, tool_runs) -> None:
    course = Course(tmp_path, capsys)
    course.run("syn", "par")
    out = course.run("drc")
    assert "Database unchanged, can skip syn" in out and "Database unchanged, can skip par" in out
    assert tool_runs == ["run_synthesis", "run_par", "run_drc"]
    out = course.run("drc")
    assert "can skip syn" in out and "can skip par" in out and "can skip drc" in out
    assert tool_runs == ["run_synthesis", "run_par", "run_drc"]


def test_a_build_whose_master_database_flags_syn_reruns_syn_and_par_once(tmp_path, capsys, tool_runs) -> None:
    course = Course(tmp_path, capsys)
    course.run("syn", "par")
    master = course.obj / "master_database.json"
    flagged = json.loads(master.read_text())
    flagged.update({"syn.needsToRerun": True, "vlsi.builtins.is_complete": True})
    master.write_text(json.dumps(flagged, indent=4))
    out = course.run("drc")
    assert "can skip syn" not in out and "can skip par" not in out
    assert tool_runs == ["run_synthesis", "run_par", "run_synthesis", "run_par", "run_drc"]
    out = course.run("drc")
    assert "can skip syn" in out and "can skip par" in out and "can skip drc" in out
    assert len(tool_runs) == 5
