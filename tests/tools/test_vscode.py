# SPDX-License-Identifier: GPL-2.0-or-later

import json
import platform
from dataclasses import replace
from pathlib import Path

import pytest

from qgsmith.features.project.context import ProjectContext
from qgsmith.features.qgis.models import QgisCommand, QgisEnvironment
from qgsmith.features.qgis.selection import QgisEnvironmentSelector
from qgsmith.features.tools.editor import (
    PythonEditorConfiguration,
    QgisPythonEditorConfigurationFactory,
)
from qgsmith.features.tools.vscode import (
    ATTACH_CONFIGURATION_NAME,
    VscodeConfigurator,
)
from qgsmith.infrastructure.jsonc import JsoncDocument


def _environment(path: str = "/qgis/bin/qgis") -> QgisEnvironment:
    return QgisEnvironment(
        command=QgisCommand(Path(path)),
        prefix=Path("/qgis"),
        standard_plugins_path=Path("/qgis/python/plugins"),
        version="3.40",
        python_command=QgisCommand(Path("/qgis/bin/python3")),
        python_version="3.12",
        qt_version="5.15",
        source="PATH",
    )


def _python_configuration(
    project: ProjectContext, environment: QgisEnvironment
) -> PythonEditorConfiguration:
    return QgisPythonEditorConfigurationFactory(project).create(environment)


def _p(path: str) -> str:
    """Return the platform-native string form of a POSIX test path."""
    return str(Path(path))


def test_vscode_create_update_preserves_user_values_and_is_idempotent(
    tmp_path: Path,
) -> None:
    project = ProjectContext(tmp_path, "plugin", tmp_path / "src" / "plugin")
    vscode_directory = tmp_path / ".vscode"
    vscode_directory.mkdir()
    (vscode_directory / "settings.json").write_text(
        '{\n  // user comment\n  "editor.tabSize": 2,\n'
        '  "python.analysis.extraPaths": '
        '["/custom", "${workspaceFolder}/src",],\n}\n',
        encoding="utf-8",
    )
    (vscode_directory / "launch.json").write_text(
        '{"version":"0.2.0",'
        '"configurations":[{"name":"User launch","type":"python"}]}',
        encoding="utf-8",
    )

    configurator = VscodeConfigurator(project)
    configurator.update(_python_configuration(project, _environment()))
    settings_path, launch_path = configurator.update(
        _python_configuration(project, _environment())
    )
    settings_content = settings_path.read_text(encoding="utf-8")
    settings = JsoncDocument(settings_path).read()
    launch = json.loads(launch_path.read_text(encoding="utf-8"))

    assert "// user comment" in settings_content
    assert settings["editor.tabSize"] == 2
    assert settings["python.defaultInterpreterPath"] == _p("/qgis/bin/python3")
    assert settings["python.analysis.extraPaths"] == [
        "/custom",
        "${workspaceFolder}/src",
        _p("/qgis/python"),
    ]
    assert launch["configurations"][0]["name"] == "User launch"
    qgsmith_launches = [
        item
        for item in launch["configurations"]
        if item["name"] == ATTACH_CONFIGURATION_NAME
    ]
    assert qgsmith_launches == [
        {
            "name": ATTACH_CONFIGURATION_NAME,
            "type": "debugpy",
            "request": "attach",
            "connect": {"host": "localhost", "port": 5678},
        }
    ]


def test_choose_environment_requires_explicit_selection_without_tty() -> None:
    environments = (_environment("/qgis-one"), _environment("/qgis-two"))

    with pytest.raises(RuntimeError, match="--qgis"):
        QgisEnvironmentSelector(environments).select()

    selector = QgisEnvironmentSelector(environments)
    assert (
        selector.select(choose=lambda choices: choices[1]) == environments[1]
    )
    assert selector.select("/qgis-one") == environments[0]
    with pytest.raises(RuntimeError, match="cancelled"):
        selector.select(choose=lambda choices: None)


def test_vscode_uses_workspace_root_for_flat_plugin_layout(
    tmp_path: Path,
) -> None:
    project = ProjectContext(tmp_path, "plugin", tmp_path)

    settings_path, _ = VscodeConfigurator(project).update(
        _python_configuration(project, _environment())
    )
    settings = json.loads(settings_path.read_text(encoding="utf-8"))

    assert settings["python.analysis.extraPaths"] == [
        "${workspaceFolder}",
        _p("/qgis/python"),
    ]


def test_vscode_uses_qgis_package_data_path_not_prefix(tmp_path: Path) -> None:
    project = ProjectContext(tmp_path, "plugin", tmp_path / "src" / "plugin")
    environment = QgisEnvironment(
        command=QgisCommand(Path("/usr/bin/qgis")),
        prefix=Path("/usr"),
        standard_plugins_path=Path("/usr/share/qgis/python/plugins"),
        version="3.40",
        python_command=QgisCommand(Path("/usr/bin/python3")),
        python_version="3.12",
        qt_version="5.15",
        source="system path",
    )

    settings_path, _ = VscodeConfigurator(project).update(
        _python_configuration(project, environment)
    )

    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert (
        _p("/usr/share/qgis/python") in settings["python.analysis.extraPaths"]
    )
    assert _p("/usr/python") not in settings["python.analysis.extraPaths"]


def test_vscode_replaces_previous_qgsmith_analysis_paths(
    tmp_path: Path,
) -> None:
    project = ProjectContext(tmp_path, "plugin", tmp_path / "src" / "plugin")
    configurator = VscodeConfigurator(project)
    first_environment = replace(
        _environment("/qgis-340"),
        standard_plugins_path=Path("/qgis-340/python/plugins"),
    )
    second_environment = replace(
        _environment("/qgis-400"),
        standard_plugins_path=Path("/qgis-400/python/plugins"),
    )
    configurator.update(_python_configuration(project, first_environment))
    configurator.update(_python_configuration(project, second_environment))

    settings = json.loads(
        (tmp_path / ".vscode" / "settings.json").read_text(encoding="utf-8")
    )

    assert settings["python.analysis.extraPaths"] == [
        "${workspaceFolder}/src",
        _p("/qgis-400/python"),
    ]
    assert settings["qgsmith.managedPythonAnalysisPaths"] == [
        "${workspaceFolder}/src",
        _p("/qgis-400/python"),
    ]


@pytest.mark.skipif(
    platform.system() == "Windows", reason="POSIX wrapper only"
)
def test_vscode_creates_executable_wrapper_for_sandbox_python(
    tmp_path: Path,
) -> None:
    project = ProjectContext(tmp_path, "plugin", tmp_path / "src" / "plugin")
    environment = _environment()
    sandbox_environment = QgisEnvironment(
        command=environment.command,
        prefix=environment.prefix,
        standard_plugins_path=environment.standard_plugins_path,
        version=environment.version,
        python_command=QgisCommand(
            Path("/usr/bin/flatpak"),
            ("run", "--command=python3", "org.qgis.qgis"),
        ),
        python_version=environment.python_version,
        qt_version=environment.qt_version,
        source="Flatpak",
    )

    settings_path, _ = VscodeConfigurator(project).update(
        _python_configuration(project, sandbox_environment)
    )
    interpreter_path = Path(
        json.loads(settings_path.read_text(encoding="utf-8"))[
            "python.defaultInterpreterPath"
        ]
    )

    assert interpreter_path.is_file()
    assert interpreter_path.stat().st_mode & 0o111
    assert (
        'exec /usr/bin/flatpak run --command=python3 org.qgis.qgis "$@"'
        in interpreter_path.read_text(encoding="utf-8")
    )


def test_vscode_rejects_invalid_extra_paths_without_replacing_settings(
    tmp_path: Path,
) -> None:
    project = ProjectContext(tmp_path, "plugin", tmp_path / "src" / "plugin")
    settings_path = tmp_path / ".vscode" / "settings.json"
    settings_path.parent.mkdir()
    settings_path.write_text(
        '{"python.analysis.extraPaths": "invalid"}\n', encoding="utf-8"
    )

    with pytest.raises(ValueError, match="extraPaths"):
        VscodeConfigurator(project).update(
            _python_configuration(project, _environment())
        )

    assert (
        settings_path.read_text(encoding="utf-8")
        == '{"python.analysis.extraPaths": "invalid"}\n'
    )


def test_vscode_does_not_write_settings_when_launch_is_invalid(
    tmp_path: Path,
) -> None:
    project = ProjectContext(tmp_path, "plugin", tmp_path / "src" / "plugin")
    vscode_directory = tmp_path / ".vscode"
    vscode_directory.mkdir()
    settings_path = vscode_directory / "settings.json"
    launch_path = vscode_directory / "launch.json"
    settings_path.write_text('{"editor.tabSize": 2}\n', encoding="utf-8")
    launch_path.write_text('{"configurations": {}}\n', encoding="utf-8")

    with pytest.raises(ValueError, match="configurations"):
        VscodeConfigurator(project).update(
            _python_configuration(project, _environment())
        )

    assert (
        settings_path.read_text(encoding="utf-8") == '{"editor.tabSize": 2}\n'
    )
    assert (
        launch_path.read_text(encoding="utf-8") == '{"configurations": {}}\n'
    )
