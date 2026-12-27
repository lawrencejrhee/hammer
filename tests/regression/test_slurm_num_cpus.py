import pytest

from hammer.vlsi.submit_command import HammerSlurmSettings, HammerSlurmSubmitCommand


def _srun_args(**settings) -> list:
    cmd = HammerSlurmSubmitCommand()
    cmd.settings = HammerSlurmSettings.from_setting({"srun_binary": "srun", **settings})
    return cmd.srun_args()


def test_num_cpus_runs_one_task_with_that_many_cpus() -> None:
    assert _srun_args(num_cpus=4, partition="eda") == \
        ["srun", "--partition", "eda", "--ntasks", "1", "--cpus-per-task", "4"]


def test_extra_args_still_come_last_and_win() -> None:
    assert _srun_args(num_cpus=4, extra_args=["--ntasks=2"])[-1] == "--ntasks=2"


def test_no_num_cpus_adds_no_task_flags() -> None:
    assert _srun_args() == ["srun"]


@pytest.mark.parametrize("cpus", [["--cpus-per-task=8"], ["--cpus-per-task", "8"], ["-c", "8"], ["-c8"],
                                  ["--cpus-per-gpu=8"]])
def test_cpus_in_extra_args_replace_num_cpus(cpus) -> None:
    assert _srun_args(num_cpus=1, extra_args=["--mem=8G", *cpus]) == ["srun", "--ntasks", "1", "--mem=8G", *cpus]


def test_other_extra_args_keep_num_cpus() -> None:
    extra = ["--constraint=avx2", "--cpu-bind=none", "--mem-per-cpu=4G"]
    assert _srun_args(num_cpus=4, extra_args=extra) == ["srun", "--ntasks", "1", "--cpus-per-task", "4", *extra]
