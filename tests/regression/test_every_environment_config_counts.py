import json
import os

import pytest

from hammer.vlsi import CLIDriver, HammerDriver, HammerDriverOptions


@pytest.mark.parametrize("suffix", ["json", "yml"])
def test_later_environment_configs_add_to_earlier_ones(tmp_path, suffix) -> None:
    configs = [{"cadence.cadence_home": "/tools", "cadence.CDS_LIC_FILE": "first"},
               {"cadence.CDS_LIC_FILE": "second", "synopsys.synopsys_home": "${cadence.cadence_home}/synopsys",
                "synopsys.synopsys_home_meta": "subst"},
               {"vlsi.core.technology": "hammer.technology.nop"}]
    paths = [tmp_path / f"{number}.{suffix}" for number in range(3)]
    for path, config in zip(paths, configs):
        path.write_text(json.dumps(config))
    driver = HammerDriver(HammerDriverOptions(
        environment_configs=[str(path) for path in paths[:2]], project_configs=[str(paths[2])],
        log_file=str(tmp_path / "log.txt"), obj_dir=str(tmp_path / "obj")))
    settings = [driver.database.get_setting(key) for key in (
        "cadence.cadence_home", "cadence.CDS_LIC_FILE", "synopsys.synopsys_home")]
    assert settings == ["/tools", "second", "/tools/synopsys"]


@pytest.mark.parametrize("options, variable", [(2, 0), (1, 1), (0, 2)])
def test_they_can_come_from_the_command_line_and_the_environment(tmp_path, monkeypatch, options, variable) -> None:
    paths = [str(tmp_path / name) for name in ("one.json", "two.json")]
    for number, path in enumerate(paths):
        with open(path, "w") as f:
            json.dump({f"env.number_{number}": f"value {number}"}, f)
    (tmp_path / "in.json").write_text(json.dumps({
        "vlsi.core.technology": "hammer.technology.nop",
        "both": "${env.number_0}, ${env.number_1}", "both_meta": "subst"}))
    monkeypatch.setenv("HAMMER_ENVIRONMENT_CONFIGS", os.pathsep.join(paths[options:]))
    with pytest.raises(SystemExit) as end:
        CLIDriver().main(args=["dump", *(word for path in paths[:options] for word in ("-e", path)),
                               "-p", str(tmp_path / "in.json"), "-o", str(tmp_path / "out.json"),
                               "--obj_dir", str(tmp_path / "obj"), "--log", str(tmp_path / "log.txt")])
    assert end.value.code == 0
    assert json.loads((tmp_path / "out.json").read_text())["both"] == "value 0, value 1"
