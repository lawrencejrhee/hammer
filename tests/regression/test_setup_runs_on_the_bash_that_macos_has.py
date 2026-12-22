import re

from tests.utils import fake_postgres

# What bash 3.2 lacks: ${x,,} and ${x^^}, associative arrays, mapfile, name references, &>>, |& and coproc.
NEWER = re.compile(r"\$\{\w+(,,?|\^\^?)[^}]*\}|(declare|local|typeset) -\w*[An]\b|&>>|\|&|"
                   r"\b(mapfile|readarray|coproc)\b")


def test_the_setup_scripts_use_nothing_newer_than_bash_3_2() -> None:
    found = []
    for path in [fake_postgres.REPO / "venv.sh", *sorted((fake_postgres.REPO / "scripts").glob("*.sh"))]:
        lines = path.read_text().splitlines()
        found += [f"{path.name}:{n}: {line.strip()}" for n, line in enumerate(lines, 1)
                  if NEWER.search(line) and not line.lstrip().startswith("#")]
    assert found == []
