import json

import pytest

from tests.regression.test_sim_tests_run_in_their_own_task import _compiled, _hammer, _write, dag, project  # noqa: F401

# Airflow 3.1.8's trigger form sends a tests field as its text split on newlines, so Enter after a line adds "".
TYPED = [["asm:all", ""], ["asm:a", "", "asm:b"], ["", "asm", ""], ["asm:a, b"], [" asm:all"], ["asm : a , b "]]


@pytest.mark.parametrize("typed", TYPED)
def test_the_tests_task_passes_on_only_the_selections_typed(dag, typed) -> None:
    ctx = dag.context("module_Top.sim_rtl_tests", sim_rtl=True, tests_sim_rtl=typed)
    dag.ns["sim_tests_"]("sim_rtl", "/obj/out.json", "/obj/rundir", **ctx)
    cmd, = dag.commands
    assert [cmd[i + 1] for i, a in enumerate(cmd) if a == "--sim_tests"] == [s.strip() for s in typed if s.strip()]


@pytest.mark.parametrize("typed", TYPED)
def test_the_tests_action_runs_every_test_the_selections_name(tmp_path, project, typed) -> None:
    _write(tmp_path)
    full = _compiled(tmp_path)
    assert _hammer(tmp_path, "sim-tests", full, *[arg for s in typed for arg in ("--sim_tests", s)]) == 0
    results = json.loads((tmp_path / "obj" / "sim-rundir" / "tests" / "results.json").read_text())["results"]
    assert [(r["test"], r["status"]) for r in results] == [("a", "PASSED"), ("b", "PASSED")]
