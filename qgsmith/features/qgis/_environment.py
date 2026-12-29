# SPDX-License-Identifier: GPL-2.0-or-later

import os
import platform
from pathlib import Path


def probe_host_environment() -> dict[str, str]:
    """Keep host Python overrides out of probes run with sandbox Python."""
    env = os.environ.copy()
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    return env


def flatpak_runtime_options(app_id: str) -> tuple[str, ...]:
    """Use sandbox paths when bypassing the Desktop launcher."""
    if app_id not in {"com.nextgis.ngqgis.ltr", "com.nextgis.ngqgis.edge"}:
        return ()
    return (
        "--env=QGIS_PREFIX_PATH=/app",
        "--env=PYTHONPATH=/app/share/ngqgis/python:"
        "/app/lib/python/site-packages",
        "--env=QT_PLUGIN_PATH=/usr/lib/plugins",
        "--env=GDAL_DATA=/app/share/gdal",
        "--env=PROJ_DATA=/app/share/proj",
    )


def windows_layout(
    executable: Path, system_name: str | None = None
) -> tuple[Path, Path, Path | None] | None:
    if (system_name or platform.system()) != "Windows":
        return None
    bin_dir = executable.parent
    root = bin_dir.parent if bin_dir.name.lower() == "bin" else bin_dir
    apps = root if root.name.lower() == "apps" else root / "apps"
    if not apps.is_dir():
        return None
    launcher = executable.stem.lower().removesuffix("-bin")
    names = (launcher, "qgis", "qgis-ltr", "qgis-dev", "ngqgis")
    prefix = next(
        (apps / name for name in names if (apps / name / "python").is_dir()),
        None,
    )
    if prefix is None:
        prefix = next(
            (
                path
                for path in sorted(apps.iterdir())
                if (path / "python" / "qgis").is_dir()
            ),
            None,
        )
    return root, apps, prefix


def runtime_environment(
    launcher: Path,
    python: Path,
    *,
    prefix: Path | None = None,
    for_probe: bool = False,
) -> dict[str, str]:
    """Prepare child variables for the runtime probe, Python and shell."""
    env = os.environ.copy()
    env.pop("PYTHONHOME", None)
    env.pop("VIRTUAL_ENV", None)
    if for_probe:
        env.pop("PYTHONPATH", None)
    path = [python.parent, launcher.parent]
    layout = windows_layout(launcher)
    if layout:
        root, apps, detected_prefix = layout
        prefix = prefix or detected_prefix
        path.extend((python.parent / "Scripts", root / "bin"))
        if prefix:
            path.extend((prefix / "bin", prefix / "python"))
        path.extend(apps / qt / "bin" for qt in ("qt6", "qt5"))
        env["OSGEO4W_ROOT"] = str(root)
    if prefix is None:
        parent = launcher.resolve().parent
        prefix = parent.parent if parent.name == "bin" else parent
    env["QGIS_PREFIX_PATH"] = str(prefix)
    _prepend(env, "PATH", path)
    _prepend(env, "PYTHONPATH", [prefix / "python"])
    if layout:
        _prepend(env, "QT_PLUGIN_PATH", [prefix / "qtplugins"])
    return env


def _prepend(env: dict[str, str], key: str, paths: list[Path]) -> None:
    existing = env.get(key) or env.get(key.capitalize(), "")
    additions = [str(path) for path in paths if path.is_dir()]
    entries = dict.fromkeys(
        (*additions, *filter(None, existing.split(os.pathsep)))
    )
    if entries:
        env.pop(key.capitalize(), None)
        env[key] = os.pathsep.join(entries)
