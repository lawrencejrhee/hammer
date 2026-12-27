import importlib
import importlib.machinery
import sys

import pytest

from hammer.vlsi import code_fingerprints as cf

COMPILED = "plugins/acme_fast" + importlib.machinery.EXTENSION_SUFFIXES[-1]

FILES = {
    "plugins/acme_synth/__init__.py":
        "from acme_base.synth import BaseSynth\nimport acme_help\nimport json\nimport stranger\n"
        "from acme_synth import inner\ntry:\n    import acme_fast\nexcept ImportError:\n    pass\n\n\n"
        "class AcmeSynth(BaseSynth):\n    pass\n\n\ntool = AcmeSynth\n",
    "plugins/acme_synth/inner.py": "INNER = 1\n",
    COMPILED: "1",
    "plugins/acme_help.py": "import acme_more.words\nHELP = 1\n",
    "plugins/acme_more/__init__.py": "",
    "plugins/acme_more/words.py": "WORDS = 1\n",
    "lib/python3/site-packages/acme_base/__init__.py": "",
    "lib/python3/site-packages/acme_base/synth/__init__.py":
        "import abc\nfrom hammer.synthesis.nop import NopSynth\nfrom acme_base.shared import SHARED\n\n\n"
        "class BaseSynth(NopSynth, abc.ABC):\n    pass\n",
    "lib/python3/site-packages/acme_base/synth/settings.tcl": "set a 1\n",
    "lib/python3/site-packages/acme_base/shared.py": "SHARED = 1\n",
    "lib/python3/site-packages/stranger/__init__.py": "X = 1\n",
}


@pytest.fixture
def plugins(tmp_path, monkeypatch):
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    monkeypatch.syspath_prepend(str(tmp_path / "lib" / "python3" / "site-packages"))
    monkeypatch.syspath_prepend(str(tmp_path / "plugins"))
    _forget()
    yield tmp_path
    _forget()


def _forget() -> None:
    for name in [n for n in sys.modules if n.split(".")[0] in ("acme_synth", "acme_help", "acme_more", "acme_base",
                                                               "stranger")]:
        del sys.modules[name]
    importlib.invalidate_caches()


def _key(monkeypatch) -> str:
    _forget()
    monkeypatch.setattr(cf, "_FIRST", {})
    return cf.tool_fingerprint("acme_synth")


@pytest.mark.parametrize("rel", ["plugins/acme_help.py", "plugins/acme_more/words.py", COMPILED,
                                 "lib/python3/site-packages/acme_base/synth/__init__.py",
                                 "lib/python3/site-packages/acme_base/synth/settings.tcl",
                                 "lib/python3/site-packages/acme_base/shared.py"])
def test_a_change_in_a_base_class_or_helper_changes_the_key(plugins, monkeypatch, rel) -> None:
    before = _key(monkeypatch)
    assert _key(monkeypatch) == before
    path = plugins / rel
    path.write_text(path.read_text() + "\nset b 2\n" if rel.endswith(".tcl") else path.read_text() + "\nY = 2\n")
    assert _key(monkeypatch) != before


def test_another_installed_package_and_the_standard_library_do_not_count(plugins, monkeypatch) -> None:
    before = _key(monkeypatch)
    (plugins / "lib/python3/site-packages/stranger/__init__.py").write_text("X = 2\n")
    assert _key(monkeypatch) == before
    labels = {line.split("=")[0].split("/")[0] for line in cf.tool_lines("acme_synth")}
    assert not {"json", "stranger", "abc", "builtins"} & labels


def test_the_modules_of_the_tools_own_package_count_once(plugins, monkeypatch) -> None:
    _key(monkeypatch)
    assert len([line for line in cf.tool_lines("acme_synth") if "inner" in line]) == 1


@pytest.mark.parametrize("tool", ["hammer.synthesis.genus", "hammer.par.innovus", "hammer.drc.pegasus",
                                  "hammer.lvs.netgen", "hammer.par.openroad", "hammer.synthesis.yosys"])
def test_a_tool_of_hammer_has_no_helper_modules(monkeypatch, tool) -> None:
    lines = cf.tool_lines(tool)
    monkeypatch.setattr(cf, "_helper_unit", lambda name, units: None)
    assert cf.tool_lines(tool) == lines
