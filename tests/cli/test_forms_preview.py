# SPDX-License-Identifier: GPL-2.0-or-later

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.cli.commands._qgis_context import LaunchContext
from qgsmith.features.forms.preview import FormPreviewError, PreviewRuntime
from qgsmith.features.project.configuration import (
    Configuration,
    ConfigurationCache,
    QgisTarget,
)
from qgsmith.features.qgis.models import QgisCommand, QgisEnvironment
from qgsmith.features.qgis.service import DiscoveryReport

_PREFIX = ["forms", "preview"]
_RUNNER = CliRunner()


@pytest.mark.parametrize("arguments", [[], ["missing.ui"], ["wrong.txt"]])
def test_preview_rejects_bad_file_before_discovery(
    tmp_path, monkeypatch, arguments
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "wrong.txt").touch()
    discover = Mock()
    monkeypatch.setattr(PreviewRuntime, "discovery", discover)
    result = _RUNNER.invoke(app, [*_PREFIX, *arguments])
    assert result.exit_code == 2, result.output
    assert "Usage: qgsmith forms preview FILE" in result.stderr
    discover.assert_not_called()


def test_preview_uses_cwd_file_and_project_qgis(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    project = tmp_path / "maps"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nname="maps"\n')
    form = tmp_path / "settings form.ui"
    form.touch()
    first = _environment(tmp_path / "first", "3.44")
    saved = _environment(tmp_path / "saved", "4.4")
    target = QgisTarget(
        "saved", saved.command, "default", project, project, project
    )
    cache = ConfigurationCache(project)
    config = cache.write(Configuration({"saved": target}, "saved"))
    before = config.read_bytes()
    service = Mock()
    service.discover_with_report.return_value = DiscoveryReport((), (first,))
    service.probe_command.side_effect = lambda cmd: (
        saved if cmd == saved.command else first
    )
    first.command.executable.touch()
    first.command.executable.chmod(0o755)
    monkeypatch.setattr(PreviewRuntime, "discovery", lambda: service)
    opened = []

    def show(runtime, path):
        opened.append((runtime.executable, path))

    monkeypatch.setattr(PreviewRuntime, "show", show)
    arguments = ["--project", "maps", *_PREFIX, form.name, "--json"]
    result = _RUNNER.invoke(app, arguments)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {
        "schemaVersion": 1,
        "data": {"file": str(form)},
        "warnings": [],
    }
    assert not result.stderr
    assert opened == [(saved.command.executable, form)]
    service.probe_command.assert_called_once_with(saved.command)

    result = _RUNNER.invoke(app, [*arguments, "--qgis", "./first"])
    assert result.exit_code == 0, result.output
    assert opened[-1] == (first.command.executable, form)
    assert config.read_bytes() == before

    result = _RUNNER.invoke(app, ["--project", "absent", *_PREFIX, form.name])
    assert result.exit_code == 2 and "--project" in result.stderr
    assert len(opened) == 2


def test_preview_does_not_pick_ambiguous_runtime_without_input(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "form.ui").touch()
    candidates = tuple(
        _environment(tmp_path / name, "4.4") for name in ("first", "second")
    )
    service = Mock()
    service.discover_with_report.return_value = DiscoveryReport((), candidates)
    monkeypatch.setattr(PreviewRuntime, "discovery", lambda: service)
    choose = Mock()
    show = Mock()
    monkeypatch.setattr(LaunchContext, "_choose_installation", choose)
    monkeypatch.setattr(PreviewRuntime, "show", show)
    result = _RUNNER.invoke(app, [*_PREFIX, "form.ui", "--no-input"])
    assert result.exit_code == 2 and "--qgis" in result.stderr, result.output
    choose.assert_not_called()
    show.assert_not_called()


def test_preview_failure_has_no_success_result(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    form = tmp_path / "form.ui"
    form.touch()
    runtime = _environment(tmp_path / "qgis", "4.4")
    service = Mock()
    service.discover_with_report.return_value = DiscoveryReport((), (runtime,))
    monkeypatch.setattr(PreviewRuntime, "discovery", lambda: service)
    monkeypatch.setattr(
        PreviewRuntime, "show", Mock(side_effect=FormPreviewError("Bad form"))
    )
    result = _RUNNER.invoke(app, [*_PREFIX, form.name, "--json"])
    assert result.exit_code == 1 and "error: Bad form" in result.stderr
    assert not result.stdout
    assert "Traceback" not in result.stderr


def test_preview_offscreen_in_real_qgis(tmp_path):
    executable = os.getenv("QGSMITH_PREVIEW_QGIS")
    if not executable:
        pytest.skip("Set QGSMITH_PREVIEW_QGIS to a QGIS launcher or selector")

    env = os.environ.copy()
    for key in (
        "HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
        "XDG_STATE_HOME",
        "XDG_RUNTIME_DIR",
        "QGIS_CUSTOM_CONFIG_PATH",
    ):
        directory = tmp_path / key
        directory.mkdir(mode=0o700)
        env[key] = str(directory)
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["TMPDIR"] = str(tmp_path)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
    (tmp_path / "preview_check.py").write_text(
        _CLOSE_ON_SHOW, encoding="utf-8"
    )
    form = tmp_path / "settings form.ui"
    form.write_text(_FORM, encoding="utf-8")
    command = [
        sys.executable,
        "-B",
        "-c",
        "from qgsmith.cli.app import main; main()",
        *_PREFIX,
        form.name,
        "--qgis",
        executable,
        "--json",
    ]

    result = subprocess.run(
        command,
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["data"] == {"file": str(form)}
    assert form.read_text() == _FORM
    assert not list(Path(env["QGIS_CUSTOM_CONFIG_PATH"]).iterdir())
    assert not list(tmp_path.glob("qgsmith-preview-*"))

    form.write_text("<ui>", encoding="utf-8")
    result = subprocess.run(
        command,
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 1, result.stderr
    assert not result.stdout
    assert f"Could not preview {form}" in result.stderr
    assert "ParseError" in result.stderr and "Traceback" not in result.stderr
    assert not list(tmp_path.glob("qgsmith-preview-*"))

    form.write_text(
        _FORM.replace(
            "QgsProjectionSelectionWidget", "QgsUnavailableWidget"
        ).replace("qgsprojectionselectionwidget.h", "qgsunavailablewidget.h"),
        encoding="utf-8",
    )
    result = subprocess.run(
        command,
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 1, result.stderr
    assert not result.stdout
    assert f"Could not preview {form}" in result.stderr
    assert "qgsunavailablewidget" in result.stderr.lower()
    assert "Traceback" not in result.stderr
    assert not list(tmp_path.glob("qgsmith-preview-*"))


def _environment(executable: Path, version: str) -> QgisEnvironment:
    return QgisEnvironment(
        command=QgisCommand(executable),
        prefix=executable.parent,
        standard_plugins_path=executable.parent,
        version=version,
        python_command=QgisCommand(Path(sys.executable)),
        python_version="",
        qt_version="",
        source="test",
    )


_CLOSE_ON_SHOW = """\
import os
from pathlib import Path

from qgis.core import QgsApplication
from qgis.gui import QgsProjectionSelectionWidget
from qgis.PyQt.QtCore import QTimer
from qgis.PyQt.QtWidgets import QDialog, QPushButton


class PreviewCheck(QDialog):
    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(0, self.check_widgets)

    def check_widgets(self):
        settings = Path(QgsApplication.qgisSettingsDirPath()).resolve()
        profile = Path(os.environ['QGIS_CUSTOM_CONFIG_PATH']).resolve()
        if not (
            settings.is_relative_to(profile)
            and isinstance(self.button, QPushButton)
            and isinstance(self.projection, QgsProjectionSelectionWidget)
        ):
            QgsApplication.exit(42)
        self.close()
"""

_FORM = """\
<ui version="4.0">
 <class>PreviewCheck</class>
 <widget class="PreviewCheck" name="PreviewCheck">
  <property name="windowTitle"><string>Projection preview</string></property>
  <widget class="QPushButton" name="button"/>
  <widget class="QgsProjectionSelectionWidget" name="projection"/>
 </widget>
 <customwidgets>
  <customwidget>
   <class>PreviewCheck</class><extends>QDialog</extends>
   <header>preview_check</header>
  </customwidget>
  <customwidget>
   <class>QgsProjectionSelectionWidget</class><extends>QWidget</extends>
   <header>qgsprojectionselectionwidget.h</header>
  </customwidget>
 </customwidgets>
</ui>
"""
