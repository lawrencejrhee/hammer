"""The next test finds the log files of the one before it closed, so one process can run every test."""
from hammer.logging import HammerVLSIFileLogger

OPENED = []


def test_a_log_file_is_open_during_a_test(tmp_path) -> None:
    OPENED.append(HammerVLSIFileLogger(str(tmp_path / "log.txt")))
    assert not OPENED[0]._file.closed


def test_the_next_test_finds_it_closed() -> None:
    assert all(logger._file.closed for logger in OPENED)
