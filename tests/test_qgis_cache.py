import json
from pathlib import Path

from qgsmith.features.qgis.cache import QgisEnvironmentCache
from qgsmith.features.qgis.models import (
    QgisCommand,
    QgisEnvironment,
    QgisEnvironmentType,
)


def test_cache_is_fully_replaced_with_only_validated_environments(
    tmp_path: Path,
) -> None:
    old_cache = tmp_path / ".qgsmith" / "qgis.json"
    old_cache.parent.mkdir()
    old_cache.write_text('{"environments":[{"old":true}]}', encoding="utf-8")
    environment = QgisEnvironment(
        command=QgisCommand(Path("/qgis")),
        prefix=Path("/prefix"),
        standard_plugins_path=Path("/prefix/python/plugins"),
        version="3.40",
        python_command=QgisCommand(Path("/python")),
        python_version="3.12",
        qt_version="5.15",
        source="PATH",
        environment_type=QgisEnvironmentType.NEXTGIS,
        process_command=QgisCommand(Path("/qgis_process")),
    )

    cache = QgisEnvironmentCache(tmp_path)
    cache.write((environment,))

    assert cache.read() == (environment,)


def test_cache_reads_environment_created_before_process_command_support(
    tmp_path: Path,
) -> None:
    environment = QgisEnvironment(
        command=QgisCommand(Path("/qgis")),
        prefix=Path("/prefix"),
        standard_plugins_path=Path("/prefix/python/plugins"),
        version="3.40",
        python_command=QgisCommand(Path("/python")),
        python_version="3.12",
        qt_version="5.15",
        source="PATH",
    )
    serialized_environment = environment.to_dict()
    serialized_environment.pop("process_command")
    cache_path = tmp_path / ".qgsmith" / "qgis.json"
    cache_path.parent.mkdir()
    cache_path.write_text(
        json.dumps({"environments": [serialized_environment]}),
        encoding="utf-8",
    )

    cached_environment = QgisEnvironmentCache(tmp_path).read()[0]

    assert cached_environment.process_command is None
