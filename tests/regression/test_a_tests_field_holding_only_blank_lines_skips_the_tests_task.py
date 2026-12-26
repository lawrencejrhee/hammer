import pytest

from tests.regression.test_sim_tests_run_in_their_own_task import dag  # noqa: F401


@pytest.mark.parametrize("key", ["tests_sim_rtl", "sim_tests"])
@pytest.mark.parametrize("field", [["", ""], [""], ["  "], ["", " ", ""]])
def test_a_tests_field_holding_only_blank_lines_skips_the_tests_task(dag, key, field) -> None:
    ctx = dag.context("module_Top.sim_rtl_tests", sim_rtl=True, **{key: field})
    with pytest.raises(dag.Skip):
        dag.ns["sim_tests_"]("sim_rtl", "/obj/out.json", "/obj/rundir", **ctx)
    assert dag.commands == []
