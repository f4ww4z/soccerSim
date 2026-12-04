import dataclasses

import pytest

from soccer_launcher import command, preflight, rcap
from soccer_launcher.config import PRESETS, LaunchConfig, _match, _players

PRESET = next(p for p in PRESETS if p.name.startswith("Z01 3v3")).config


def test_preset_is_valid():
    assert PRESET.simulator == "z01" and PRESET.validate() == []


@pytest.mark.parametrize("cfg, fragment", [
    (_match(_players((1, 2, 3), (1, 2)), simulator="z01"), "1v1, 2v2 or 3v3"),
    (_match(_players((1, 2, 3, 4), (1, 2, 3, 4)), simulator="z01"), "1v1, 2v2 or 3v3"),
    (_match(_players((1, 2, 3)), simulator="z01"), "1v1, 2v2 or 3v3"),
    (_match(_players((1, 2, 3), (1, 2, 3)), simulator="z01", continuous=True), "two halves"),
    (LaunchConfig(simulator="z01"), "runs matches"),
    (dataclasses.replace(PRESET, z01_referee="x"), "Z01 referee"),
    (dataclasses.replace(PRESET, z01_gc_version="v3"), "Z01 GC version"),
])
def test_invalid(cfg, fragment):
    assert any(fragment in e for e in cfg.validate())


def test_one_vs_one_is_valid():
    assert _match(_players((1,), (1,)), simulator="z01").validate() == []


def test_build_command():
    argv, env = command.build_command(PRESET)
    assert argv == ["python3", "docker/z01/z01_match.py", "--players", "3", "--half-minutes", "10", "--matches", "1",
                    "--referee", "soccersim", "--gc-version", "v20", "--tag", "launcher", "--viewer"]
    assert env == {}
    assert "z01_match.py" in command.render(PRESET)


def test_build_command_headless():
    argv, _ = command.build_command(dataclasses.replace(PRESET, viewer=False))
    assert "--viewer" not in argv


def test_from_dict_round_trip():
    cfg = dataclasses.replace(PRESET, z01_referee="zl", z01_gc_version="v12")
    back = LaunchConfig.from_dict(cfg.to_dict())
    assert (back.simulator, back.z01_referee, back.z01_gc_version) == ("z01", "zl", "v12")
    assert LaunchConfig.from_dict({}).z01_referee == "soccersim"


def test_preflight_needs_docker_not_rcap(tmp_path, monkeypatch):
    info = rcap.inspect(tmp_path)  # no rcap clone here
    (tmp_path / "docker" / "z01").mkdir(parents=True)
    script = tmp_path / "docker" / "z01" / "z01_match.py"
    script.write_text("")
    monkeypatch.setattr(preflight.shutil, "which", lambda name: "/usr/bin/docker")
    checks = preflight.run(PRESET, info, True, tmp_path, env={}, platform="Linux")
    assert preflight.blocking(checks) == []
    assert not any("rcap" in c.text or "build" in c.text for c in checks)
    monkeypatch.setattr(preflight.shutil, "which", lambda name: None)
    assert any("docker" in c.text for c in preflight.blocking(preflight.run(PRESET, info, True, tmp_path, env={})))
    script.unlink()
    monkeypatch.setattr(preflight.shutil, "which", lambda name: "/usr/bin/docker")
    assert any("z01_match.py" in c.text for c in preflight.blocking(preflight.run(PRESET, info, True, tmp_path, env={})))
