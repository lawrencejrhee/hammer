import json
import sys
import uuid
from pathlib import Path

import pytest

from hammer.vlsi import CLIDriver, HammerTool
from tests.utils import sky130_scl_project as scl

CALIBRE = '''import json
import os

from hammer.lvs.nop import NopLVS


class CalibreLVS(NopLVS):
    @property
    def steps(self):
        return self.make_steps_from_methods([self.generate_lvs_run_file])

    @property
    def lvs_run_file(self):
        return os.path.join(self.run_dir, "lvs_run_file")

    def generate_lvs_run_file(self) -> bool:
        with open(self.lvs_run_file, "w") as f:
            f.write("".join(f'INCLUDE "{deck.path}"\\n' for deck in self.get_lvs_decks()))
        return True

    def do_post_steps(self):
        with open(self.lvs_run_file) as run_file, open(os.path.join(self.run_dir, "runs"), "a") as runs:
            decks = [line.split('"')[1] for line in run_file]
            runs.write(json.dumps([[deck, open(deck).read()] for deck in decks]) + "\\n")
        return super().do_post_steps()


tool = CalibreLVS
'''
DEFAULT = "nda/s8/V2.0.1/LVS/Calibre/lvsControlFile_s8"
FILTERS = "\nLVS FILTER D  OPEN  SOURCE\nLVS FILTER D  OPEN  LAYOUT\n"


@pytest.fixture
def work(tmp_path, monkeypatch):
    """A sky130_fd_sc_hd design with a Calibre LVS plugin that notes the decks it includes and their text."""
    work = scl.project(tmp_path)
    scl.isolate(monkeypatch, work)
    package = f"mentor_{uuid.uuid4().hex[:8]}"
    scl.write(tmp_path / "site" / package / "calibre" / "__init__.py", CALIBRE)
    monkeypatch.syspath_prepend(str(tmp_path / "site"))
    hd = tmp_path / "pdk" / "sky130A" / "libs.ref" / "sky130_fd_sc_hd"
    tlef = (tmp_path / "pdk" / "sky130_scl" / "sky130_scl_9T_tech" / "lef" / "sky130_scl_9T.tlef").read_text()
    for name, text in (("lib/sky130_fd_sc_hd__tt_025C_1v80.lib", "library (cells) { }\n"),
                       ("techlef/sky130_fd_sc_hd__nom.tlef", tlef), ("techlef/sky130_fd_sc_hd__min.tlef", tlef),
                       ("cdl/sky130_fd_sc_hd.cdl", "* cells\n"), ("verilog/sky130_fd_sc_hd.v", "// cells\n"),
                       ("verilog/primitives.v", "// cells\n")):
        scl.write(hd / name, text)
    design = json.loads((work / "design.yml").read_text())
    design.update({"technology.sky130.stdcell_library": "sky130_fd_sc_hd",
                   "technology.sky130.sky130_nda": str(tmp_path / "nda"),
                   "vlsi.core.lvs_tool": f"{package}.calibre"})
    del design["technology.sky130.lvs_deck_sources"], design["vlsi.technology.placement_site"]
    scl.write(work / "design.yml", json.dumps(design))
    yield work
    for name in [name for name in sys.modules if name.startswith(package)]:
        del sys.modules[name]


def own_rule(tool: HammerTool) -> bool:
    with open(tool.lvs_run_file) as run_file, open(run_file.read().split('"')[1], "a") as deck:
        deck.write("// own rule\n")
    return True


class _Driver(CLIDriver):
    def get_extra_lvs_hooks(self):
        return [HammerTool.make_post_insertion_hook("setup_calibre_lvs_deck", own_rule)]


def _run(work: Path, capsys, action: str, settings=None, driver=CLIDriver, args=()):
    """The exit code and the log of an action, and the decks each Calibre LVS so far has read."""
    args = list(args)
    for path in (work / "design.yml", work / "signoff.yml", scl.write(work / "own.json", json.dumps(settings or {}))):
        args += ["-p", str(path)]
    capsys.readouterr()
    with pytest.raises(SystemExit) as cm:
        driver().main(args=args + ["--obj_dir", str(work / "build"), "--log", str(work / "log.txt"), action])
    runs = work / "build" / "lvs-rundir" / "runs"
    return cm.value.code, capsys.readouterr().out, \
        [json.loads(line) for line in runs.read_text().splitlines()] if runs.exists() else []


@pytest.mark.parametrize("name", [DEFAULT, "own/my_deck"])
def test_calibre_lvs_reads_a_copy_of_the_deck_without_the_lines_of_the_run_file(tmp_path, work, capsys, name):
    scl.write(tmp_path / DEFAULT, "// default\n")
    (tmp_path / "own").mkdir()
    (tmp_path / name).write_bytes(b'LVS BOX a\n// 0.13 \xb5m\n  SOURCE PATH "x"\nSOURCE PRIMARY x\n'
                                  b'SOURCE SYSTEM SPICE\nVIRTUAL CONNECT REPORT NO\nLVS REPORT "x"\n'
                                  b'ERC MAXIMUM RESULTS ALL\nLVS BOX b\n')
    settings = {} if name == DEFAULT else {"technology.sky130.lvs_deck_sources": [str(tmp_path / name)]}
    code, log, runs = _run(work, capsys, "lvs", settings)
    assert code == 0, log
    assert runs == [[[str(work / "build" / "tech-sky130-cache" / "lvsControlFile_s8"),
                      "LVS BOX a\n// 0.13 \ufffdm\nLVS BOX b\n" + FILTERS]]]


def test_calibre_lvs_does_not_need_the_cadence_kit(tmp_path, work, capsys):
    scl.write(tmp_path / DEFAULT, "// default\n")
    code, log, runs = _run(work, capsys, "lvs", {"technology.sky130.sky130_cds": "not/installed"})
    assert code == 0 and len(runs) == 1, log


def test_a_driver_can_change_the_copy_right_after_its_step_and_no_other_action_resets_it(tmp_path, work, capsys):
    scl.write(tmp_path / DEFAULT, "// default\n")
    for args in ((), ("--force",)):
        code, log, runs = _run(work, capsys, "lvs", driver=_Driver, args=args)
        assert code == 0, log
    assert [run[0][1] for run in runs] == ["// default\n" + FILTERS + "// own rule\n"] * 2
    path, text = runs[1][0]
    code, log, _ = _run(work, capsys, "syn")
    assert code == 0, log
    assert Path(path).read_text() == text


def test_without_the_deck_only_lvs_stops_and_names_the_file_and_the_setting(tmp_path, work, capsys):
    code, log, _ = _run(work, capsys, "syn")
    assert code == 0, log
    default = [str(tmp_path / DEFAULT)]
    for settings, sources in (({}, default), ({}, default), ({"technology.sky130.lvs_deck_sources": []}, [])):
        code, log, runs = _run(work, capsys, "lvs", settings)
        assert code != 0 and runs == []
        assert log.count(f"There is no Calibre LVS deck {sources}: set technology.sky130.lvs_deck_sources") == 1
    code, log, runs = _run(work, capsys, "lvs", {"technology.sky130.stdcell_library": "sky130_scl",
                                                 "vlsi.technology.placement_site": "CoreSite"})
    assert code == 0 and runs == [[]], log


@pytest.mark.parametrize("relative", [False, True])
def test_a_change_of_the_deck_or_of_a_file_beside_it_reruns_only_lvs(work, capsys, relative):
    deck = scl.write(work / "own" / "my_deck", "INCLUDE rules\n")
    settings = {"technology.sky130.lvs_deck_sources": ["own/my_deck" if relative else str(deck)]}
    code, log, _ = _run(work, capsys, "syn", settings)
    assert code == 0, log
    for count, name in ((1, None), (1, None), (2, "my_deck"), (3, "rules")):
        if name is not None:
            scl.write(deck.with_name(name), f"// {name} changed\n")
        code, log, runs = _run(work, capsys, "lvs", settings)
        assert code == 0, log
        assert len(runs) == count
    assert runs[1][0][1] == "// my_deck changed\n" + FILTERS
    code, log, _ = _run(work, capsys, "syn", settings)
    assert code == 0 and "Database unchanged, can skip syn" in log, log
