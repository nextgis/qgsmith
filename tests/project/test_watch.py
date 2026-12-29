# SPDX-License-Identifier: GPL-2.0-or-later

import os
import shutil
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.features.i18n import xml
from qgsmith.features.project import watch
from qgsmith.features.project.context import ProjectLocator


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(
        app, ["project", "create", "maps", "--no-setup", "--layout", "root"]
    )
    assert result.exit_code == 0, result.output
    return ProjectLocator().at(tmp_path / "maps")


def _polls(monkeypatch, changes):
    now = 0.0
    actions = iter(changes)

    def poll(interval):
        nonlocal now
        now += interval
        action = next(actions, None)
        if action is None:
            raise KeyboardInterrupt
        action()

    monkeypatch.setattr(watch, "sleep", poll)
    monkeypatch.setattr(watch, "monotonic", lambda: now)


def _idle():
    pass


def _watch_cli(project, *options):
    return CliRunner().invoke(
        app,
        [
            "--project",
            str(project.root),
            "project",
            "watch",
            "--no-reload",
            *options,
        ],
    )


def test_watch_recovers_from_glob_rejected_by_older_pathlib(
    project, monkeypatch
):
    config = project.root / "pyproject.toml"
    original = config.read_text()
    invalid = original + '\n[tool.qgsmith.forms]\nfiles = ["**.ui"]\n'
    glob = Path.glob

    def older_glob(path, pattern):
        if pattern == "**.ui":
            raise ValueError(
                "Invalid pattern: '**' can only be an entire path component"
            )
        yield from glob(path, pattern)

    # Exercise the native error where available and emulate it on newer Python.
    try:
        list(config.parent.glob("**.ui"))
    except ValueError:
        pass
    else:
        monkeypatch.setattr(Path, "glob", older_glob)
    _polls(
        monkeypatch,
        [
            lambda: config.write_text(invalid),
            *([_idle] * 6),
            lambda: config.write_text(original),
            *([_idle] * 8),
        ],
    )
    result = _watch_cli(project)
    assert result.exit_code == 0, (result.stderr, result.exception)
    assert result.stdout.count("Built ") == 2
    assert result.stderr.count("Build failed:") == 1
    assert "Invalid pattern" in result.stderr


def test_watch_recovers_from_unknown_form_encoding(project, monkeypatch):
    config = project.root / "pyproject.toml"
    with config.open("a") as stream:
        stream.write('\n[tool.qgsmith.forms]\nfiles = ["panel.ui"]\n')
    form = project.source_root / "panel.ui"
    form.write_bytes(
        b'<?xml version="1.0" encoding="missing-codec"?>'
        b"<ui><class>Panel</class></ui>"
    )

    def compile_form(args, **kwargs):
        code = b"from PyQt6 import QtCore\ndef retranslateUi(): pass\n"
        return CompletedProcess(args, 0, code, b"")

    monkeypatch.setattr(
        "qgsmith.features.forms.generator.subprocess.run", compile_form
    )
    _polls(
        monkeypatch,
        [
            lambda: form.write_text("<ui><class>Panel</class></ui>"),
            *([_idle] * 8),
        ],
    )
    result = _watch_cli(project)
    assert result.exit_code == 0, (result.stderr, result.exception)
    assert result.stderr.count("Build failed:") == 1
    assert "panel.ui" in result.stderr and "unknown encoding" in result.stderr
    assert result.stdout.count("Built ") == 1
    assert (project.root / "build/maps/ui_panel.py").is_file()


def test_xml_parser_does_not_convert_key_error(monkeypatch):
    def fail(*args, **kwargs):
        raise KeyError("unexpected parser failure")

    monkeypatch.setattr(xml.ET, "fromstring", fail)
    with pytest.raises(KeyError, match="unexpected parser failure"):
        xml.parse(b"<ui/>")


def test_watch_rejects_active_log_added_to_build_inputs(project, monkeypatch):
    monkeypatch.chdir(project.root)
    config = project.root / "pyproject.toml"
    original = config.read_text()
    invalid = original + (
        '\n[[tool.qgsmith.build.files]]\nsource = "watch.log"\n'
        'target = "data/diagnostics.txt"\n'
    )
    log = project.root / "watch.log"
    artifact = project.root / "build/maps/data/diagnostics.txt"

    def verify_log_rejected():
        assert "The active watch log is a build input" in log.read_text()
        assert not artifact.exists()

    _polls(
        monkeypatch,
        [
            lambda: config.write_text(invalid),
            *([_idle] * 12),
            verify_log_rejected,
            lambda: config.write_text(original),
            *([_idle] * 12),
        ],
    )
    result = _watch_cli(project, "--log-file", "watch.log")
    assert result.exit_code == 0, (result.stderr, result.exception)
    assert result.stderr.count("Build failed:") == 1
    assert result.stdout.count("Built ") == 2
    assert not artifact.exists()


def test_watch_debounces_and_does_not_observe_publication(
    project, monkeypatch
):
    output = project.root / "custom"
    source = project.source_root
    added = source / "extra.py"
    entry = source / "__init__.py"
    definition = entry.read_bytes()
    _polls(
        monkeypatch,
        [
            _idle,
            lambda: entry.write_bytes(definition + b"\nFLAG = 1\n"),
            lambda: added.write_text("VALUE = 2\n"),
            *([_idle] * 5),
            added.unlink,
            *([_idle] * 9),
        ],
    )
    observer = watch.ProjectWatch(project, output)
    batches = observer.changes()
    assert next(batches) == ()
    assert observer.build(()).package == output / "maps"
    batch = next(batches)
    assert batch == (entry, added)
    assert observer.build(batch).error is None
    assert (output / "maps/extra.py").read_text() == "VALUE = 2\n"
    assert b"FLAG = 1" in (output / "maps/__init__.py").read_bytes()
    batch = next(batches)
    assert batch == (added,)
    assert observer.build(batch).error is None
    assert not (output / "maps/extra.py").exists()
    with pytest.raises(KeyboardInterrupt):
        next(batches)


def test_watch_updates_glob_matches_and_ignores_outputs(project, monkeypatch):
    config = project.root / "pyproject.toml"
    with config.open("a") as stream:
        stream.write(
            '\n[[tool.qgsmith.build.files]]\nsource = "**/*.svg"\n'
            'target = "assets"\n'
        )
    project = ProjectLocator().at(project.root)
    output = project.root / "custom"
    added = project.root / "icons/deep/logo.svg"
    artifact = output / "maps/assets/icons/deep/logo.svg"

    def add():
        added.parent.mkdir(parents=True)
        added.write_text("first")

    _polls(
        monkeypatch,
        [
            add,
            *([_idle] * 8),
            lambda: added.write_text("second"),
            *([_idle] * 8),
            added.unlink,
            *([_idle] * 16),
        ],
    )
    observer = watch.ProjectWatch(project, output)
    batches = observer.changes()

    assert next(batches) == ()
    assert observer.build(()).error is None
    assert not artifact.exists()
    for text in ("first", "second"):
        batch = next(batches)
        assert batch == (added,)
        assert observer.build(batch).error is None
        assert artifact.read_text() == text
    batch = next(batches)
    assert batch == (added,)
    assert observer.build(batch).error is None
    assert not artifact.exists()
    with pytest.raises(KeyboardInterrupt):
        next(batches)


@pytest.mark.skipif(
    not shutil.which("rcc"), reason="Qt resource compiler required"
)
@pytest.mark.parametrize("mode", ["qrc", "toml"])
def test_watch_rebuilds_resource_and_recovers_after_missing_input(
    project, monkeypatch, mode
):
    root = project.root
    config = root / "pyproject.toml"
    asset = root / "add.svg"
    asset.write_text("<svg id='first'/>")
    if mode == "qrc":
        relative = os.path.relpath(asset, project.source_root)
        qrc = project.source_root / "icons.qrc"
        qrc.write_text(
            f"<RCC><qresource><file>{relative}</file></qresource></RCC>"
        )
        settings = (
            f'[tool.qgsmith.resources]\nfiles = ["{qrc.relative_to(root)}"]'
        )
    else:
        settings = (
            '[[tool.qgsmith.resources.collections]]\nname = "icons"\n'
            'prefix = "/maps"\nfiles = ["add.svg"]'
        )
    config.write_text(config.read_text() + "\n" + settings + "\n")
    observer = watch.ProjectWatch(ProjectLocator().at(root))
    _polls(
        monkeypatch,
        [
            lambda: asset.write_text("<svg id='second'/>"),
            *([_idle] * 5),
            asset.unlink,
            *([_idle] * 5),
            lambda: asset.write_text("<svg id='third'/>"),
            *([_idle] * 8),
        ],
    )

    batches = observer.changes()
    assert observer.build(next(batches)).error is None
    generated = root / "build/maps/icons_rc.py"
    first = generated.read_bytes()
    assert next(batches) == (asset,)
    assert observer.build((asset,)).error is None
    second = generated.read_bytes()
    assert first != second
    failed = observer.build(next(batches))
    assert failed.package is None and "add.svg" in failed.error
    assert generated.read_bytes() == second
    assert observer.build(next(batches)).error is None
    assert generated.read_bytes() != second
    with pytest.raises(KeyboardInterrupt):
        next(batches)


def test_watch_replans_after_configuration_and_form_errors(
    project, monkeypatch
):
    root = project.root
    config = root / "pyproject.toml"
    original = config.read_text()
    form = project.source_root / "panel.ui"
    form.write_text("<ui><class>Panel</class></ui>")
    updated = original.replace(
        "[tool.qgsmith.build]\n",
        '[tool.qgsmith.build]\noutput = "generated"\n',
    ) + (f'\n[tool.qgsmith.forms]\nfiles = ["{form.relative_to(root)}"]\n')

    def compile_form(args, **kwargs):
        code = b"from PyQt6 import QtCore\ndef retranslateUi(): pass\n"
        return CompletedProcess(args, 0, code, b"")

    monkeypatch.setattr(
        "qgsmith.features.forms.generator.subprocess.run", compile_form
    )
    _polls(
        monkeypatch,
        [
            lambda: config.write_text("[broken"),
            *([_idle] * 5),
            lambda: config.write_text(updated),
            *([_idle] * 5),
            lambda: form.write_text("<ui>"),
            *([_idle] * 5),
            lambda: form.write_text("<ui><class>Panel</class></ui>"),
            *([_idle] * 5),
        ],
    )
    observer = watch.ProjectWatch(project)
    batches = observer.changes()
    assert observer.build(next(batches)).package == root / "build/maps"
    failure = observer.build(next(batches))
    assert failure.package is None and "pyproject.toml" in failure.error
    assert observer.build(next(batches)).package == root / "generated/maps"
    failure = observer.build(next(batches))
    assert failure.package is None and "panel.ui" in failure.error
    assert observer.build(next(batches)).package == root / "generated/maps"
    assert (root / "generated/maps/ui_panel.py").exists()


def test_watch_updates_copied_forms_without_watching_compiler_dependencies(
    project, monkeypatch
):
    root = project.root
    forms = root / "panels"
    forms.mkdir()
    form = forms / "main-panel.ui"
    reference = forms / "unmanaged.qrc"
    content = (
        "<ui><class>Panel</class><resources>"
        '<include location="unmanaged.qrc"/>'
        "</resources></ui>"
    )
    form.write_text(content)
    with (root / "pyproject.toml").open("a") as stream:
        stream.write(
            '\n[tool.qgsmith.forms]\ncompile=false\nfiles=["panels/*.ui"]\n'
        )

    def unexpected(*args, **kwargs):
        pytest.fail("Copy mode must not invoke pyuic")

    monkeypatch.setattr("qgsmith.features.forms.compiler.generate", unexpected)
    _polls(
        monkeypatch,
        [
            reference.touch,
            *([_idle] * 5),
            lambda: form.write_text(content.replace("Panel", "NewPanel")),
            *([_idle] * 5),
            form.unlink,
            *([_idle] * 5),
        ],
    )
    observer = watch.ProjectWatch(ProjectLocator().at(root))
    batches = observer.changes()
    assert observer.build(next(batches)).error is None
    copied = root / "build/maps/panels/main-panel.ui"
    assert copied.read_text() == content
    assert next(batches) == (form,)
    assert observer.build((form,)).error is None
    assert copied.read_bytes() == form.read_bytes()
    assert next(batches) == (form,)
    assert observer.build((form,)).error is None
    assert not copied.exists()


@pytest.mark.skipif(
    not shutil.which("lrelease") or not shutil.which("lconvert"),
    reason="Qt Linguist tools required",
)
def test_watch_rebuilds_translation_after_catalog_edit(project, monkeypatch):
    root = project.root
    configuration = root / "pyproject.toml"
    with configuration.open("a") as stream:
        stream.write('\n[tool.qgsmith.i18n]\nfiles = ["*.ts"]\n')
    source = project.source_root / "dialog.py"
    source.write_text(
        "from qgis.PyQt.QtCore import QCoreApplication\n"
        'LABEL = QCoreApplication.translate("Maps", "Map")\n'
    )
    catalog = root / "maps_ru.ts"
    xml = (
        '<TS version="2.1" language="ru"><context><name>Maps</name><message>'
        "<source>Map</source><translation>{}</translation>"
        "</message></context></TS>"
    )
    catalog.write_text(xml.format("Карта"))
    observer = watch.ProjectWatch(ProjectLocator().at(root))
    _polls(
        monkeypatch,
        [lambda: catalog.write_text(xml.format("Схема")), *([_idle] * 5)],
    )
    batches = observer.changes()
    initial = observer.build(next(batches))
    assert initial.package, initial.error
    artifact = initial.package / "maps_ru.qm"
    original = artifact.read_bytes()
    batch = next(batches)
    assert batch == (catalog,)
    result = observer.build(batch)
    assert result.package, result.error
    assert artifact.read_bytes() != original


@pytest.mark.parametrize("option", [[], ["--no-reload"]])
def test_watch_cli_keeps_errors_and_reports_recovery(
    project, monkeypatch, option
):
    entry = project.source_root / "__init__.py"
    original = entry.read_bytes()
    entry.write_text("invalid !")
    _polls(monkeypatch, [lambda: entry.write_bytes(original), *([_idle] * 6)])
    result = CliRunner().invoke(
        app, ["--project", str(project.root), "project", "watch", *option]
    )
    assert result.exit_code == 0, (result.stderr, result.exception)
    assert result.stdout.splitlines() == [
        f"Built {project.root / 'build/maps'} (1 changed)"
    ]
    assert "Build failed:" in result.stderr
    assert "__init__.py" in result.stderr
    assert result.stderr.count("Automatic plugin reload is unavailable") == (
        not option
    )
    assert "Stopped watching." in result.stderr
    assert "\r" not in result.stderr


@pytest.mark.parametrize("profile", [None, "other", "default"])
def test_watch_run_only_starts_once_when_target_is_absent(
    project, monkeypatch, profile
):
    entry = project.source_root / "__init__.py"
    original = entry.read_bytes()
    entry.write_text("invalid !")
    _polls(
        monkeypatch,
        [
            lambda: entry.write_bytes(original),
            *([_idle] * 5),
            lambda: entry.write_bytes(original + b"\nFLAG = True\n"),
            *([_idle] * 6),
        ],
    )
    calls = []
    destination = project.root / "profiles/default"
    environment = object()

    class LaunchContext:
        def __init__(self, ctx, *, require_project):
            self.invocation = SimpleNamespace(cwd=project.root.parent)
            assert require_project

        def environment(self, qgis, *, no_input):
            assert qgis == "chosen" and no_input
            assert (project.root / "build/maps/__init__.py").is_file()
            return environment

        def profile(self, selected, name, *, user, isolated):
            assert selected is environment and name == "default"
            assert user and not isolated
            return destination

    class QgisLauncher:
        def __init__(self, selected, cwd):
            assert selected is environment and cwd == project.root.parent

        def start_desktop(self, path):
            calls.append(path)
            return SimpleNamespace(pid=41)

    def list_processes():
        calls.append("list")
        return (SimpleNamespace(pid=42, profile=profile),)

    command = "qgsmith.cli.commands.project_watch"
    monkeypatch.setattr(f"{command}.LaunchContext", LaunchContext)
    monkeypatch.setattr(f"{command}.QgisLauncher", QgisLauncher)
    monkeypatch.setattr(f"{command}.list_processes", list_processes)

    result = CliRunner().invoke(
        app,
        [
            "--project",
            str(project.root),
            "project",
            "watch",
            "--run",
            "--no-reload",
            "--qgis",
            "chosen",
            "-p",
            "default",
            "--user",
            "--no-input",
        ],
    )
    assert result.stdout.count("Built ") == 2
    if profile == "other":
        assert result.exit_code == 0, result.stderr
        assert calls == ["list", destination]
        assert "Started QGIS (PID 41)" in result.stdout
    else:
        assert result.exit_code == 1, result.stderr
        assert calls == ["list"]
        assert "Cannot rule out an existing QGIS" in result.stderr
        assert "Started QGIS" not in result.stdout
