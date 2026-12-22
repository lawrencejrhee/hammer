import os
import shutil
import subprocess
import sys

import pytest

from tests.utils import fake_postgres, pip_setup

pytestmark = pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None,
                                reason="uv_setup.sh needs bash")

needs_no_system_libnsl = pytest.mark.skipif(os.path.exists("/usr/lib64/libnsl.so.1"), reason="this system has libnsl")


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    """The system commands without curl and dnf."""
    directory = tmp_path_factory.mktemp("tools")
    fake_postgres.system_tools(directory)
    for name in ("curl", "dnf"):
        if os.path.lexists(directory / name):
            (directory / name).unlink()
    return str(directory)


@pytest.fixture
def box(tmp_path, tools):
    box = pip_setup.Box(tmp_path, tools)
    for name in ("curl", "dnf"):
        (tmp_path / "bin" / name).unlink()
    return box


@pytest.mark.skipif(sys.platform != "linux" or os.uname().machine != "x86_64", reason="slang is built for x86 Linux")
def test_without_curl_python_downloads_slang(box, tmp_path) -> None:
    slang = box.checkout / "tools" / "slang" / "slang"
    subprocess.run(["tar", "czf", str(box.flags / "slang.tar.gz"), "-C", str(slang.parent), "slang"], check=True)
    slang.unlink()
    res = box.run("setup")
    assert res.returncode == 0, res.stdout + res.stderr
    assert slang.exists() and any("urlretrieve" in c for c in box.calls("env -c"))


def test_a_system_without_dnf_needs_no_libnsl(box) -> None:
    box.libnsl.unlink()
    res = box.run("setup")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "libnsl" not in res.stdout


@needs_no_system_libnsl
def test_a_dnf_that_cannot_download_libnsl_does_not_stop_setup(box, tmp_path) -> None:
    box.libnsl.unlink()
    fake_postgres.executable(tmp_path / "bin" / "dnf", "#!/bin/sh\necho 'No such command: download' >&2\nexit 1\n")
    res = box.run("setup")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "not installed. Only Cadence tools need it" in res.stdout


@needs_no_system_libnsl
def test_a_dnf_that_works_fetches_libnsl(box, tmp_path) -> None:
    box.libnsl.unlink()
    fake_postgres.executable(tmp_path / "bin" / "dnf", "#!/bin/sh\ntouch libnsl-2.34.x86_64.rpm\n")
    fake_postgres.executable(tmp_path / "bin" / "rpm2cpio", "#!/bin/sh\necho \"$1\"\n")
    fake_postgres.executable(tmp_path / "bin" / "cpio", "#!/bin/sh\nmkdir -p usr/lib64; cat > usr/lib64/libnsl.so.1\n")
    res = box.run("setup")
    assert res.returncode == 0, res.stdout + res.stderr
    assert box.libnsl.read_text() == "libnsl-2.34.x86_64.rpm\n" and str(box.libnsl) in res.stdout.splitlines()
