import json
from types import SimpleNamespace

from hammer.par.innovus import Innovus
from hammer.vlsi import HammerDriver, HammerDriverOptions


class _Objects(list):
    """Several objects of the database of Innovus: a filter and an attribute apply to all of them."""

    def filter(self, keep):
        return _Objects(filter(keep, self))

    def __getattr__(self, name):
        return _Objects(getattr(one, name) for one in self)


def test_the_script_runs_with_the_names_that_innovus_has(tmp_path) -> None:
    (tmp_path / "top.v").write_text("module top(input a, output b); assign b = a; endmodule\n")
    (tmp_path / "config.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "vlsi.core.par_tool": "hammer.par.innovus",
        "vlsi.inputs.hierarchical.mode": "top",
        "vlsi.inputs.hierarchical.config_source": "manual",
        "vlsi.inputs.hierarchical.manual_modules": [{"top": ["block", "unused"]}],
        "vlsi.technology.extra_macro_sizes": [],
        "par.inputs.input_files": [str(tmp_path / "top.v")],
        "par.inputs.top_module": "top",
        "par.innovus.version": "251",
        "par.innovus.use_python": True,
    }))
    driver = HammerDriver(HammerDriverOptions(environment_configs=[], project_configs=[str(tmp_path / "config.json")],
                                              log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "obj")))
    assert driver.load_par_tool()
    tool = driver.par_tool
    assert isinstance(tool, Innovus)
    run_dir = tmp_path / "obj/par-rundir"
    run_dir.mkdir(parents=True)
    assert tool.write_regs()

    views = []
    parts = _Objects(SimpleNamespace(name=name, module=SimpleNamespace(name=module))
                     for name, module in (("u0", "block"), ("group", "wrapper"), ("group/u1", "block")))
    cells = _Objects([SimpleNamespace(base_name="dff", is_sequential=True),
                      SimpleNamespace(base_name="inv", is_sequential=False)])
    pins = SimpleNamespace(to_db_list=lambda: [SimpleNamespace(name="u0/r_reg/Q", direction="out")])
    exec("\n".join(tool.output), {
        "flatten_ilm": lambda: views.append("flat"),
        "unflatten_ilm": lambda: views.append("folded"),
        "db": lambda: SimpleNamespace(hinsts=lambda: parts if views[-1] == "flat" else _Objects(),
                                      lib_cells=lambda: cells),
        "all_registers": lambda **options: pins,
    })
    assert views == ["flat", "folded"]
    assert json.loads((run_dir / "find_child_modules.json").read_text()) == {"block": ["u0", "group/u1"], "unused": []}
    assert json.loads((run_dir / "find_regs_cells.json").read_text()) == ["dff"]
    assert json.loads((run_dir / "find_regs_paths.json").read_text()) == ["u0/r_reg/Q"]
