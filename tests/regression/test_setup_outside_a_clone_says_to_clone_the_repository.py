import pytest

from hammer.shell import sledgehammer_cli


def test_a_copy_installed_without_a_clone_says_how_to_get_one(tmp_path, monkeypatch) -> None:
    def started(*args):
        raise AssertionError(f"setup started: {args}")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sledgehammer_cli, "REPO", str(tmp_path / "site-packages"))
    monkeypatch.setattr(sledgehammer_cli.os, "execvpe", started)
    monkeypatch.setattr(sledgehammer_cli.sys, "argv", ["sledgehammer", "setup"])
    with pytest.raises(SystemExit, match="needs a clone of the repository"):
        sledgehammer_cli.main()
