# SPDX-License-Identifier: GPL-2.0-or-later

import json
from dataclasses import replace
from pathlib import Path

import pytest

from qgsmith.features.project.configuration import (
    Configuration,
    ConfigurationCache,
    ConfigurationError,
    QgisTarget,
)
from qgsmith.features.qgis.models import QgisCommand, QgisEnvironment


def _environment() -> QgisEnvironment:
    return QgisEnvironment(
        command=QgisCommand(Path("/qgis/bin/qgis")),
        prefix=Path("/qgis"),
        standard_plugins_path=Path("/qgis/python/plugins"),
        version="3.40",
        python_command=QgisCommand(Path("/qgis/bin/python3")),
        python_version="3.12",
        qt_version="5.15",
        source="PATH",
    )


def _target(profile: str = "default") -> QgisTarget:
    return QgisTarget(
        distribution="vanilla",
        command=_environment().command,
        profile=profile,
        profiles_root=Path("/profiles"),
        profile_dir=Path(f"/profiles/{profile}"),
        plugins_dir=Path(f"/profiles/{profile}/python/plugins"),
    )


def test_read_legacy_configuration_preserves_targets_and_active(tmp_path):
    cache = ConfigurationCache(tmp_path)
    target = _target()
    second = replace(_target("custom"), distribution="nextgis")
    legacy = Configuration(
        targets={"vanilla": target, "nextgis": second}, active="nextgis"
    ).to_dict()
    for value in legacy["qgis"]["targets"].values():
        del value["command"]
        value["environment"] = _environment().to_dict()
    legacy["qgis"]["discovered"] = [_environment().to_dict()]
    legacy["venv"] = ".venv"
    cache.path.parent.mkdir()
    cache.path.write_text(json.dumps(legacy))

    loaded = cache.read()
    assert loaded.active_target == second
    assert loaded.targets == {"vanilla": target, "nextgis": second}
    assert json.loads(cache.path.read_text()) == legacy
    cache.write(loaded)
    updated = json.loads(cache.path.read_text())
    assert "venv" not in updated and "discovered" not in updated["qgis"]
    assert cache.read() == loaded


def test_profiles_survive_switching_between_flatpak_installations(tmp_path):
    cache = ConfigurationCache(tmp_path)

    def target(channel, profile):
        command = QgisCommand(
            Path("/usr/bin/flatpak"), ("run", f"com.nextgis.ngqgis.{channel}")
        )
        return replace(
            _target(profile), command=command, distribution="nextgis-flatpak"
        )

    ltr = target("ltr", "stable")
    edge = target("edge", "testing")
    cache.write(Configuration().with_target(ltr).with_target(edge))
    saved = cache.read()
    assert saved.active_target == edge
    assert saved.target_for(ltr.command) == ltr
    updated = target("ltr", "another")
    cache.write(saved.with_target(updated))
    assert cache.read().active_target == updated
    assert cache.read().target_for(edge.command) == edge
    assert len(cache.read().targets) == 2


def test_read_missing_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="project setup"):
        ConfigurationCache(tmp_path).read()


def test_active_target_without_targets_raises() -> None:
    with pytest.raises(ConfigurationError, match="project setup"):
        _ = Configuration().active_target


def test_multiple_targets_without_active_require_selection():
    configuration = Configuration(
        targets={
            "vanilla": _target(),
            "nextgis": replace(_target(), distribution="nextgis"),
        }
    )
    with pytest.raises(ConfigurationError, match="--qgis"):
        _ = configuration.active_target


def test_invalid_json_raises(tmp_path: Path) -> None:
    path = tmp_path / ".qgsmith" / "configure.json"
    path.parent.mkdir(parents=True)
    path.write_text("not json", encoding="utf-8")

    with pytest.raises(ConfigurationError, match="Invalid JSON"):
        ConfigurationCache(tmp_path).read()


def test_configuration_rejects_symlink_to_another_project(tmp_path):
    foreign = ConfigurationCache(tmp_path / "other project")
    foreign.write(Configuration())
    before = foreign.path.read_bytes()
    project = tmp_path / "project"
    project.mkdir()
    try:
        (project / ".qgsmith").symlink_to(
            foreign.path.parent, target_is_directory=True
        )
    except (NotImplementedError, OSError):
        pytest.skip("Directory symlinks are unavailable")
    cache = ConfigurationCache(project)

    with pytest.raises(ConfigurationError, match="symbolic link"):
        cache.read_or_default()
    with pytest.raises(ConfigurationError, match="symbolic link"):
        cache.write(Configuration(active="nextgis"))
    assert foreign.path.read_bytes() == before
