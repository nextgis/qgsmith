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
        environment=_environment(),
        profile=profile,
        profiles_root=Path("/profiles"),
        profile_dir=Path(f"/profiles/{profile}"),
        plugins_dir=Path(f"/profiles/{profile}/python/plugins"),
    )


def test_round_trip_preserves_targets_active_venv(tmp_path: Path) -> None:
    cache = ConfigurationCache(tmp_path)
    configuration = Configuration(
        targets={"vanilla": _target()},
        active="vanilla",
        venv=Path(".venv"),
    )

    cache.write(configuration)
    loaded = cache.read()

    assert loaded.active == "vanilla"
    assert loaded.venv == Path(".venv")
    assert "vanilla" in loaded.targets
    assert loaded.targets["vanilla"].profile == "default"


def test_discovered_round_trip(tmp_path: Path) -> None:
    cache = ConfigurationCache(tmp_path)
    cache.write(Configuration(discovered=(_environment(),)))

    loaded = cache.read()

    assert len(loaded.discovered) == 1
    assert loaded.discovered[0].version == "3.40"


def test_write_discovered_preserves_targets_and_active(
    tmp_path: Path,
) -> None:
    cache = ConfigurationCache(tmp_path)
    cache.write(
        Configuration(targets={"vanilla": _target()}, active="vanilla")
    )

    cache.write_discovered((_environment(),))
    loaded = cache.read()

    assert "vanilla" in loaded.targets
    assert loaded.active == "vanilla"
    assert len(loaded.discovered) == 1


def test_read_missing_raises(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="init"):
        ConfigurationCache(tmp_path).read()


def test_active_target_without_targets_raises() -> None:
    with pytest.raises(ConfigurationError, match="init"):
        Configuration().active_target


def test_invalid_json_raises(tmp_path: Path) -> None:
    path = tmp_path / ".qgsmith" / "configure.json"
    path.parent.mkdir(parents=True)
    path.write_text("not json", encoding="utf-8")

    with pytest.raises(ConfigurationError, match="Invalid JSON"):
        ConfigurationCache(tmp_path).read()
