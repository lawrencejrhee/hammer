from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name

from tests.utils import fake_postgres

try:
    import tomllib
except ImportError:
    import tomli as tomllib

PYPROJECT = tomllib.loads((fake_postgres.REPO / "pyproject.toml").read_text())
DEPENDENCIES = {canonicalize_name(r.name): r.specifier for r in map(Requirement, PYPROJECT["project"]["dependencies"])}


def test_pydantic_may_be_as_old_as_2_6_3() -> None:
    assert [v for v in ("2.6.3", "2.11.7", "2.12.5") if v not in DEPENDENCIES["pydantic"]] == []


def test_the_lock_file_has_the_same_requirements() -> None:
    lock = tomllib.loads((fake_postgres.REPO / "uv.lock").read_text())
    hammer = next(package for package in lock["package"] if package["name"] == PYPROJECT["project"]["name"])
    always = [d for d in hammer["metadata"]["requires-dist"] if "marker" not in d]
    assert {d["name"]: SpecifierSet(d["specifier"]) for d in always} == DEPENDENCIES


def test_poetry_installs_the_folders_that_the_wheel_has() -> None:
    folders = PYPROJECT["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"]
    assert [package["include"] for package in PYPROJECT["tool"]["poetry"]["packages"]] == folders


def test_poetry_resolves_for_python_3_only() -> None:
    python = SpecifierSet(PYPROJECT["tool"]["poetry"]["dependencies"]["python"])
    assert [v for v in ("3.9", "3.11", "3.14", "4.0") if v in python] == ["3.9", "3.11", "3.14"]
