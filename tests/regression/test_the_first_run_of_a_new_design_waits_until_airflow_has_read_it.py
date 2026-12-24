import configparser
import getpass
import json
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from hammer.shell import sledgehammer_cli as cli

DAG = f"sledgehammer_top_{getpass.getuser()}"
NOT_READ = f"Traceback (most recent call last):\nairflow.exceptions.DagNotFound: Dag id {DAG} not found in DagModel\n"
ALIVE = (0, "Found one alive job.\n", "")
NONE_ALIVE = (1, "", "No alive jobs found.\n")
NO_ANSWER = (1, "", "sqlalchemy.exc.OperationalError: connection refused\n")


class Airflow:
    """An Airflow that refuses the design for some seconds, by a clock that only moves while the command sleeps."""

    def __init__(self, seconds: float, error: str = NOT_READ, scheduler=ALIVE, ctrl_c: str = "") -> None:
        self.seconds, self.error, self.scheduler, self.ctrl_c = seconds, error, scheduler, ctrl_c
        self.now = 0.0
        self.checks = 0
        self.triggers: list = []

    def __call__(self, *args, capture=True):
        if args[:2] == ("jobs", "check"):
            self.checks += 1
            if self.ctrl_c == "check":
                raise KeyboardInterrupt
            return self.scheduler
        if args[:2] == ("dags", "trigger"):
            self.triggers.append(args[2:])
            if self.ctrl_c == f"trigger {len(self.triggers)}":
                raise KeyboardInterrupt
            if self.now < self.seconds:
                return 1, "", self.error
        return 0, "", ""

    def sleep(self, seconds: float) -> None:
        if self.ctrl_c == "pause":
            raise KeyboardInterrupt
        self.now += seconds
        assert self.now < 1000, "the wait does not end"


@pytest.fixture
def syn(tmp_path, monkeypatch, capsys):
    """Runs `sledgehammer syn` against such an Airflow and gives its exit status or message, and what it printed."""
    dags, obj_dir = tmp_path / "dags", tmp_path / "build" / "top"
    dags.mkdir()
    obj_dir.mkdir(parents=True)
    (dags / f"{DAG}.py").write_text(f'OBJ_DIR = "{obj_dir}"\n')
    monkeypatch.setattr(cli, "_dags_folder", lambda: (str(dags), "test"))
    monkeypatch.setattr(cli, "_end_by_ctrl_c", sys.exit)

    def run(airflow: Airflow):
        monkeypatch.setattr(cli, "_airflow", airflow)
        monkeypatch.setattr(cli, "time", SimpleNamespace(sleep=airflow.sleep, monotonic=lambda: airflow.now,
                                                         time=time.time, strftime=time.strftime))
        try:
            end = cli._cmd_run(["syn", "-t", "top", "--no-wait"])
        except SystemExit as e:
            end = e.code
        said = capsys.readouterr()
        return end, said.out + said.err
    return run


@pytest.mark.parametrize("scheduler", [ALIVE, NO_ANSWER], ids=["alive", "unknown"])
def test_a_design_that_airflow_reads_a_little_later_is_run_then(syn, scheduler) -> None:
    airflow = Airflow(20, scheduler=scheduler)
    end, said = syn(airflow)
    assert end == 0 and f"{DAG} run cli_" in said
    assert said.count("waiting for it") == 1 and "Traceback" not in said
    assert len(airflow.triggers) > 2 and len(set(airflow.triggers)) == 1 and airflow.checks == 1
    assert json.loads(airflow.triggers[0][-1])["syn"] is True


def test_a_design_that_airflow_knows_is_run_at_once(syn) -> None:
    airflow = Airflow(0)
    end, said = syn(airflow)
    assert (end, airflow.now, len(airflow.triggers), airflow.checks) == (0, 0, 1, 0) and "waiting" not in said


def test_a_design_that_airflow_never_reads_ends_with_the_command_that_says_why(syn) -> None:
    airflow = Airflow(float("inf"))
    end, said = syn(airflow)
    assert "trigger failed" in end and "sledgehammer dags list-import-errors" in end and "Traceback" not in said
    assert "restart the stack once no stage is running" in end
    assert cli._NEW_DAG_WAIT <= airflow.now < cli._NEW_DAG_WAIT + 10


def test_a_new_design_without_a_running_stack_is_not_waited_for(syn) -> None:
    airflow = Airflow(float("inf"), scheduler=NONE_ALIVE)
    end, said = syn(airflow)
    assert airflow.now == 0 and "Start the stack" in end and "waiting" not in said


def test_any_other_failure_is_shown_and_not_tried_again(syn) -> None:
    airflow = Airflow(float("inf"), error="sqlalchemy.exc.OperationalError: connection refused\n")
    end, said = syn(airflow)
    assert end == "[sledgehammer] trigger failed" and "connection refused" in said
    assert len(airflow.triggers) == 1


@pytest.mark.parametrize("ctrl_c", ["trigger 1", "check", "pause", "trigger 2"])
def test_ctrl_c_names_the_command_that_stops_a_run_that_was_started_already(syn, ctrl_c) -> None:
    airflow = Airflow(float("inf"), ctrl_c=ctrl_c)
    end, said = syn(airflow)
    assert end.endswith(f"\n  sledgehammer cancel {airflow.triggers[0][2]}") and "triggered" not in said


def test_a_shell_loop_over_designs_sees_that_ctrl_c_ended_the_command() -> None:
    code = "from hammer.shell import sledgehammer_cli as cli; print('a'); cli._end_by_ctrl_c('stopped')"
    p = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[2], capture_output=True,
                       text=True)
    assert (p.returncode, p.stdout, p.stderr) == (-signal.SIGINT, "a\n", "stopped\n")


def test_the_wait_covers_what_airflow_takes_to_find_and_read_a_file() -> None:
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read(Path(__file__).resolve().parents[2] / "airflow.cfg")

    def takes(*keys: str) -> int:
        return sum(cfg.getint("dag_processor", key) for key in (*keys, "dag_file_processor_timeout"))

    assert takes("refresh_interval", "bundle_refresh_check_interval") <= cli._NEW_DAG_WAIT / 2
    assert takes("min_file_process_interval") <= cli._NEW_DAG_WAIT
