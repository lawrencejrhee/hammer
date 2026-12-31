import json

from hammer.vlsi import design_share, fingerprints

from tests.regression.test_pulled_design_hits_the_owners_cache import (  # noqa: F401
    FakeDB, db, tool_runs, _alice_design, _hammer, _run_dag)

RTL = '''`include "beside.vh"
module dummy(input a, output b); reg m [0:1]; assign b = a; initial $readmemh("data/rom.hex", m); endmodule
'''


def test_a_pulled_copy_holds_the_files_that_scripts_and_rtl_name_and_hits_the_owners_cache(tmp_path, db, tool_runs,
                                                                                           monkeypatch) -> None:
    alice = _alice_design(tmp_path)
    sdc = f"source {alice}/tcl/clock.sdc\nsource ../../../tcl/pins.sdc\n"
    files = {"rtl/top.v": RTL, "rtl/beside.vh": "`define W 1\n", "data/rom.hex": "0\n", "constraints/io.sdc": sdc,
             "tcl/clock.sdc": "0\n", "tcl/pins.sdc": "0\n", "plans/plan.txt": "0\n"}
    for name, text in files.items():
        (alice / name).parent.mkdir(exist_ok=True)
        (alice / name).write_text(text)
    config = json.loads((alice / "design.yml").read_text())
    config.update({"vlsi.inputs.custom_sdc_files": ["../../../constraints/io.sdc"], "my.plan": "Read plans/plan.txt"})
    (alice / "design.yml").write_text(json.dumps(config))
    obj = alice / "build" / "dummy"
    monkeypatch.chdir(alice)
    _hammer("build", [str(alice / "env.yml")], [str(alice / "design.yml")], str(obj), tmp_path)
    _run_dag(str(obj / "hammer_dag.py"), tmp_path)
    bundle = design_share.bundle_from_dag(str(obj / "hammer_dag.py"), owner="alice")
    assert db.publish("dummy", bundle.manifest, bundle.data, bundle.bundle_sha)
    db.share("dummy", "bob")
    alices_keys = list(db.blobs)

    db.user = "bob"
    into = tmp_path / "bob" / "pulled"
    summary = design_share.pull("alice", "dummy", str(into), fetch=db.fetch)
    assert {name: (into / name).read_text() for name in files if (into / name).is_file()} == files
    db.loads.clear()
    _run_dag(summary["dag_file"], tmp_path)
    assert db.loads == alices_keys and len(alices_keys) == 1 and len(tool_runs) == 1


HOOKS = """import glob
import os


def plan(x):
    folder = "tcl"
    for name in ("one", "two"):
        x.append(f"source ../../../{folder}/{name}.tcl")
    for path in glob.glob("plans/*.txt"):
        x.append(path)
    x.append(open(os.path.join(os.path.dirname(__file__), "beside", x.get_setting("my.name"))).read())
    x.append(open(os.environ["CHIP_PINS"]).read())
    with open(os.path.join(folder, "note.txt"), "w") as f:
        f.write("done")
"""


def test_a_shared_design_carries_the_files_that_its_hook_code_names(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("CHIP_PINS", "plans/pins.csv")
    names = ("tcl/one.tcl", "tcl/two.tcl", "plans/plan.txt", "plans/pins.csv", "hooks/beside/cells.txt")
    for name in (*names, "tcl/other.tcl", "tcl/note.txt"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("0\n")
    (tmp_path / "hooks" / "plan.py").write_text(HOOKS)
    obj = tmp_path / "build" / "dummy"
    lookup = fingerprints.NameLookup([str(tmp_path), str(obj / "par-rundir")], settings={"my.name": "cells.txt"},
                                     build_dir=str(obj))
    module = str(tmp_path / "hooks" / "plan.py")
    named = design_share._hook_files(str(tmp_path), [module], lambda path: True, lookup)[1]
    assert set(named) - {module} == {str(tmp_path / name) for name in names}
