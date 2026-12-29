# SPDX-License-Identifier: GPL-2.0-or-later

import shutil

import pytest

from qgsmith.features.build import translation_checks
from qgsmith.features.project.context import ProjectLocator


@pytest.fixture
def project(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname="maps"\n[tool.qgsmith.i18n]\nfiles=["ru.ts"]\n'
    )
    (tmp_path / "__init__.py").write_text(
        "from qgis.PyQt.QtCore import QCoreApplication\n"
        'QCoreApplication.translate("Maps", "Title")\n'
    )
    (tmp_path / "ru.ts").write_text(
        '<TS version="2.1" language="ru"><context><name>Maps</name><message>'
        "<source>Title</source><translation>Название</translation>"
        "</message></context></TS>"
    )
    return ProjectLocator().discover(tmp_path)


@pytest.mark.skipif(
    not shutil.which("lrelease") or not shutil.which("lconvert"),
    reason="Qt Linguist required",
)
def test_release_application_analyzes_and_compiles_without_writes(project):
    result = translation_checks.check_translation_release(project)
    assert result.complete, result.errors()
    assert result.catalogs.snapshots.keys() == {"ru.ts"}
    assert [message.source for message in result.all_messages()] == ["Title"]
    assert not list(project.root.rglob("*.qm"))
    assert not (project.root / "build").exists()


def test_release_application_retains_analysis_on_qt_failure(
    project, monkeypatch
):
    def fail(*args, **kwargs):
        raise FileNotFoundError("test lrelease missing")

    monkeypatch.setattr("subprocess.run", fail)
    result = translation_checks.check_translation_release(project)
    assert not result.complete
    assert result.catalogs.snapshots.keys() == {"ru.ts"}
    assert any(
        item.code == "I18N013" and "lrelease missing" in item.reason
        for item in result.diagnostics
    )


def test_incomplete_analysis_does_not_execute_release_tools(
    project, monkeypatch
):
    (project.root / "ru.ts").write_text("<invalid")

    def unexpected(*args, **kwargs):
        pytest.fail(
            "Release processing must not run for an incomplete analysis"
        )

    monkeypatch.setattr(translation_checks.Delivery, "prepare", unexpected)
    monkeypatch.setattr(translation_checks, "compile_forms", unexpected)
    result = translation_checks.check_translation_release(project)
    assert not result.complete
    assert result.diagnostics
    assert "I18N013" not in {item.code for item in result.diagnostics}


def test_release_application_includes_form_validation(project, monkeypatch):
    form = project.source_root / "panel.ui"
    form.write_text(
        '<ui version="4.0"><class>Panel</class>'
        '<widget class="QWidget" name="Panel"/></ui>'
    )
    project.qgsmith_settings["forms"] = {"files": ["panel.ui"]}
    completed = []

    def verified_translation(delivery, context, *, release):
        assert context == project and release
        completed.append("translations")
        return {}

    def missing_form_tool(command, **kwargs):
        assert completed == ["translations"] and command[0] == "pyuic6"
        raise FileNotFoundError("test pyuic6 missing")

    monkeypatch.setattr(
        translation_checks.Delivery, "compile", verified_translation
    )
    monkeypatch.setattr("subprocess.run", missing_form_tool)
    result = translation_checks.check_translation_release(project)
    assert not result.complete and result.forms == {"panel.ui"}
    assert any(
        item.code == "I18N013" and "panel.ui" in item.reason
        for item in result.diagnostics
    )


@pytest.mark.parametrize("format_args", [[], ["--json"], ["-f", "json"]])
def test_release_tool_stderr_is_not_disclosed(
    project, monkeypatch, format_args, caplog
):
    import subprocess

    from typer.testing import CliRunner

    from qgsmith.cli.app import app

    secret = "arbitrary-unlabelled-credential"
    monkeypatch.chdir(project.root)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args, 1, b"", secret.encode()
        ),
    )
    phrase = "Password=part-of-the-translation"
    for path in (project.root / "__init__.py", project.root / "ru.ts"):
        path.write_text(path.read_text().replace("Title", phrase))
    with caplog.at_level("DEBUG", logger="qgsmith"):
        run = CliRunner().invoke(
            app,
            [
                "i18n",
                "check",
                "--release",
                "--log-file",
                "i18n.log",
                *format_args,
            ],
        )
    assert run.exit_code == 1 and "I18N013" in run.output
    log = (project.root / "i18n.log").read_text()
    assert "I18N013" in log and "Qt lrelease" in log
    assert secret not in run.output + caplog.text + log
    if format_args:
        assert phrase in run.stdout


def test_convert_tool_stderr_is_not_disclosed(project, monkeypatch):
    import subprocess

    from typer.testing import CliRunner

    from qgsmith.cli.app import app

    monkeypatch.chdir(project.root)
    secret = b"arbitrary-converter-credential"
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args, 1, b"", secret
        ),
    )
    run = CliRunner().invoke(app, ["i18n", "convert", "ru.ts", "ru.xlf"])
    assert run.exit_code == 1 and "Qt lconvert" in run.stderr
    assert secret.decode() not in run.output
    assert not (project.root / "ru.xlf").exists()
