# SPDX-License-Identifier: GPL-2.0-or-later

import json
import shutil

import pytest
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.features.package.packager import PluginPackager
from qgsmith.features.project.artifact_receipt import ArtifactReceipt
from qgsmith.features.project.context import ProjectLocator

_COMPONENTS = (
    "configuration",
    "structure",
    "metadata",
    "python",
    "forms",
    "resources",
    "translations",
)


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    created = CliRunner().invoke(app, ["project", "create", "maps"])
    assert created.exit_code == 0, created.output
    return tmp_path / "maps"


def run(project, *options):
    return CliRunner().invoke(
        app, ["--project", str(project), "project", "check", *options]
    )


def tree(project):
    return {
        path.relative_to(project): path.read_bytes()
        if path.is_file()
        else None
        for path in project.rglob("*")
    }


def summary(result, code):
    assert result.exit_code == code, result.output
    envelope = json.loads(result.stdout)
    assert envelope["schemaVersion"] == 1
    assert envelope["data"]["complete"] is (code == 0)
    rows = {item["name"]: item for item in envelope["data"]["components"]}
    assert tuple(rows) == _COMPONENTS
    return rows, envelope["warnings"]


def append(project, content):
    with (project / "pyproject.toml").open("a", encoding="utf-8") as stream:
        stream.write(content)


def test_project_check_reports_components_without_writing_or_importing(
    project,
):
    (project / "plugin.py").write_text(
        'raise RuntimeError("never import plugin code")\n'
    )
    before = tree(project)
    rows, warnings = summary(run(project, "--strict", "--json"), 0)
    assert not warnings and all(
        item["status"] == "passed" for item in rows.values()
    )
    result = run(project, "--quiet")
    assert result.exit_code == 0 and not result.stderr
    assert all(component in result.stdout for component in _COMPONENTS)
    assert tree(project) == before


def test_project_check_keeps_independent_failures(project):
    config = project / "pyproject.toml"
    config.write_text(
        config.read_text().replace(
            'requires-qgis = ">=3.40,<=4.99"', 'requires-qgis = "invalid"'
        )
    )
    (project / "__init__.py").unlink()
    (project / "plugin.py").write_text("def broken(:\n")
    (project / "panel.ui").write_text("<ui>")
    (project / "icons.qrc").write_text("<RCC />")
    append(
        project,
        '\n[tool.qgsmith.forms]\nfiles=["panel.ui"]\n[tool.qgsmith.resources]\nfiles=["missing.qrc"]\n',
    )
    before = tree(project)
    result = run(project, "--json")
    rows, _ = summary(result, 1)
    for name in (
        "structure",
        "metadata",
        "python",
        "resources",
        "translations",
    ):
        assert rows[name]["status"] == "failed", result.output
    assert rows["forms"]["status"] == "failed"
    assert "plugin.py" in rows["python"]["diagnostics"][0]["reason"]
    assert tree(project) == before


def test_invalid_toml_has_json_summary(project):
    (project / "pyproject.toml").write_text("[project\n")
    before = tree(project)
    rows, _ = summary(run(project, "--json"), 1)
    assert rows["configuration"]["status"] == "failed"
    assert all(rows[name]["status"] == "skipped" for name in _COMPONENTS[1:])
    assert tree(project) == before


def test_project_check_rejects_unmanaged_build_metadata(project):
    target = project / "build/maps/metadata.txt"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"foreign metadata")
    before = tree(project)
    rows, _ = summary(run(project, "--json"), 1)
    assert rows["structure"]["status"] == "failed"
    assert (
        "cannot prove ownership"
        in rows["structure"]["diagnostics"][0]["reason"]
    )
    assert tree(project) == before


@pytest.mark.parametrize(
    "state",
    [
        ".qgsmith-maps.lock",
        ".qgsmith-maps.json",
        ".qgsmith-maps.pending/input.txt",
    ],
)
def test_project_check_detects_build_state_overlapping_an_input(
    project, state
):
    path = project / "build" / state
    path.parent.mkdir(parents=True)
    path.write_bytes(b"user input")
    config = project / "pyproject.toml"
    entry = f'{{source="build/{state}", target="input.txt"}}'
    content = config.read_text().replace(
        'source = "."',
        f'source = "."\nfiles=[{entry}]',
    )
    config.write_text(content)
    before = tree(project)
    rows, _ = summary(run(project, "--json"), 1)
    assert rows["structure"]["status"] == "failed"
    assert (
        "Build state would overwrite a build input"
        in rows["structure"]["diagnostics"][0]["reason"]
    )
    assert tree(project) == before


@pytest.mark.parametrize("state", ["lock", "receipt"])
def test_archive_state_input_blocks_check_and_pack_without_writes(
    project, state
):
    context = ProjectLocator().at(project)
    archive = PluginPackager(context).archive_target()
    receipt = ArtifactReceipt(project, archive.parent, context.package_name)
    path = (
        receipt.lock_path
        if state == "lock"
        else receipt.archive_receipt(archive)
    )
    path.parent.mkdir()
    path.write_bytes(b"user input")
    config = project / "pyproject.toml"
    entry = f'{{source="dist/{path.name}", target="input.txt"}}'
    config.write_text(
        config.read_text().replace(
            'source = "."', f'source = "."\nfiles=[{entry}]'
        )
    )

    before = tree(project)
    rows, _ = summary(run(project, "--json"), 1)
    assert rows["structure"]["status"] == "failed"
    reason = rows["structure"]["diagnostics"][0]["reason"]
    assert "Archive state overlaps a build input" in reason
    result = CliRunner().invoke(
        app, ["--project", str(project), "package", "build"]
    )
    assert result.exit_code == 1 and reason in result.stderr
    assert tree(project) == before


@pytest.mark.skipif(not shutil.which("rcc"), reason="Qt rcc required")
@pytest.mark.parametrize(
    "command,configured,override,blocked",
    [
        ("check", "assets/dist", None, True),
        ("build", "assets/dist", None, True),
        ("build", "dist", "assets/dist", True),
        ("check", "assets-sibling/dist", None, False),
        ("build", "assets-sibling/dist", None, False),
        ("build", "assets/dist", "assets-sibling/dist", False),
    ],
)
def test_archive_output_inside_qrc_directory(
    project, command, configured, override, blocked
):
    assets = project / "assets"
    assets.mkdir()
    (assets / "icon.svg").write_text("<svg/>")
    (project / "icons.qrc").write_text(
        "<RCC><qresource><file>assets</file></qresource></RCC>"
    )
    append(
        project,
        '\n[tool.qgsmith.resources]\nfiles = ["icons.qrc"]\n'
        f'\n[tool.qgsmith.package]\noutput = "{configured}"\n',
    )
    before = tree(project)
    directory = project / (override or configured)
    archive = directory / "maps-0.1.0.zip"
    if command == "check":
        rows, _ = summary(run(project, "--json"), int(blocked))
        if blocked:
            reason = rows["structure"]["diagnostics"][0]["reason"]
            assert (
                "declared Qt resource input" in reason
                and str(archive) in reason
            )
    else:
        args = ["--project", str(project), "package", "build"]
        if override:
            args += ["-o", str(directory)]
        result = CliRunner().invoke(app, args)
        assert result.exit_code == int(blocked), result.output
        if blocked:
            assert "declared Qt resource input" in result.stderr
            assert str(archive) in result.stderr
        else:
            assert archive.is_file()
            assert CliRunner().invoke(app, args).exit_code == 0
    if command == "check" or blocked:
        assert tree(project) == before


@pytest.mark.skipif(not shutil.which("rcc"), reason="Qt rcc required")
def test_archive_override_keeps_hidden_state_out_of_qrc(project):
    state = project / ".qgsmith/archives"
    state.mkdir(parents=True)
    (state / "icon.svg").write_text("<svg/>")
    (project / "icons.qrc").write_text(
        "<RCC><qresource><file>.qgsmith/archives</file></qresource></RCC>"
    )
    append(project, '\n[tool.qgsmith.resources]\nfiles = ["icons.qrc"]\n')
    output = project / "alternate output"
    args = ["--project", str(project), "package", "build", "-o", str(output)]
    for _ in range(2):
        result = CliRunner().invoke(app, args)
        assert result.exit_code == 0, result.output
    assert (output / "maps-0.1.0.zip").is_file()


@pytest.mark.parametrize("blocked", ["dist", "dist-parent", "build-parent"])
def test_project_check_rejects_file_in_output_directory_chain(
    project, blocked
):
    if blocked == "build-parent":
        config = project / "pyproject.toml"
        config.write_text(
            config.read_text().replace(
                'source = "."', 'source = "."\noutput = "blocked/deep/build"'
            )
        )
    elif blocked == "dist-parent":
        append(
            project, '\n[tool.qgsmith.package]\noutput = "blocked/deep/dist"\n'
        )
    (project / ("dist" if blocked == "dist" else "blocked")).write_bytes(
        b"not a directory"
    )
    before = tree(project)
    rows, _ = summary(run(project, "--json"), 1)
    assert rows["configuration"]["status"] == "failed"
    assert (
        "not a directory" in rows["configuration"]["diagnostics"][0]["reason"]
    )
    assert tree(project) == before


def test_unknown_qrc_encoding_has_full_json_summary(project):
    append(project, '\n[tool.qgsmith.resources]\nfiles=["icons.qrc"]\n')
    (project / "icons.qrc").write_bytes(
        b'<?xml version="1.0" encoding="not-a-real-encoding"?><RCC/>'
    )
    before = tree(project)
    rows, _ = summary(run(project, "--json"), 1)
    assert rows["resources"]["status"] == "failed"
    reason = rows["resources"]["diagnostics"][0]["reason"]
    assert "icons.qrc" in reason and "unknown encoding" in reason
    assert tree(project) == before


def test_qrc_parser_does_not_convert_keyerror_to_input_error(
    project, monkeypatch
):
    from qgsmith.features.project.context import ProjectLocator
    from qgsmith.features.resources import compiler

    append(project, '\n[tool.qgsmith.resources]\nfiles=["icons.qrc"]\n')
    (project / "icons.qrc").write_bytes(b"<RCC/>")

    def broken(*args, **kwargs):
        raise KeyError("unexpected parser failure")

    monkeypatch.setattr(compiler.ET, "parse", broken)
    with pytest.raises(KeyError, match="unexpected parser failure"):
        compiler.collections(ProjectLocator().at(project))


def test_project_check_accepts_owned_outputs_without_touching_them(project):
    result = CliRunner().invoke(
        app, ["--project", str(project), "project", "build"]
    )
    assert result.exit_code == 0, result.output
    before = tree(project)
    mtimes = {path: path.stat().st_mtime_ns for path in project.rglob("*")}
    summary(run(project, "--json"), 0)
    assert tree(project) == before
    assert {
        path: path.stat().st_mtime_ns for path in project.rglob("*")
    } == mtimes


def test_project_check_leaves_valid_pending_journal_unchanged(project):
    from qgsmith.features.build.publication import BuildPublication
    from qgsmith.features.project.context import ProjectLocator
    from qgsmith.infrastructure.filesystem.atomic import Replacement

    publication = BuildPublication(
        ProjectLocator().at(project), project / "build"
    )
    target = project / "build/maps/metadata.txt"
    target.parent.mkdir(parents=True)
    change = Replacement(target, None, b"published before interruption")
    publication._stage([change])
    publication._publish_pending([change])
    before = tree(project)
    summary(run(project, "--json"), 0)
    assert tree(project) == before
    assert publication.pending.is_dir() and not publication.receipt.exists()


def test_strict_promotes_metadata_warning(project):
    config = project / "pyproject.toml"
    config.write_text(
        config.read_text().replace(
            "[tool.qgsmith]\n", '[tool.qgsmith]\ncategory = "Other"\n'
        )
    )
    before = tree(project)
    rows, warnings = summary(run(project, "--json"), 0)
    assert (
        rows["metadata"]["status"] == "warning"
        and "unknown-category" in warnings[0]
    )
    rows, warnings = summary(run(project, "--strict", "--json"), 1)
    assert rows["metadata"]["status"] == "failed" and not warnings
    assert tree(project) == before


@pytest.mark.skipif(
    any(
        not shutil.which(tool)
        for tool in ("pyuic6", "rcc", "lrelease", "lconvert")
    ),
    reason="Qt tools required",
)
def test_checks_real_qt_components_before_packaging(project):
    append(
        project,
        """
[tool.qgsmith.forms]
files=["panel.ui"]
[tool.qgsmith.resources]
files=["icons.qrc"]
[tool.qgsmith.i18n]
files=["de.ts"]
metadata=false
[tool.qgsmith.i18n.release.coverage]
de=100
""",
    )
    (project / "panel.ui").write_text(
        '<ui version="4.0"><class>Panel</class>'
        '<widget class="QWidget" name="Panel"/>'
        '<resources><include location="icons.qrc"/></resources></ui>'
    )
    (project / "icons.qrc").write_text(
        "<RCC><qresource><file>icon.svg</file></qresource></RCC>"
    )
    (project / "icon.svg").write_text("<svg/>")
    (project / "plugin.py").write_text(
        'QCoreApplication.translate("Panel", "Map")\n'
    )
    catalog = project / "de.ts"
    catalog.write_text(
        '<TS version="2.1" language="de"><context><name>Panel</name>'
        "<message><source>Map</source><translation>Karte</translation>"
        "</message></context></TS>"
    )
    before = tree(project)
    rows, _ = summary(run(project, "--json"), 0)
    assert all(
        rows[name]["status"] == "passed"
        for name in ("forms", "resources", "translations")
    )
    assert tree(project) == before
    catalog.write_text(
        catalog.read_text().replace(
            "<translation>", '<translation type="unfinished">'
        )
    )
    before = tree(project)
    rows, _ = summary(run(project, "--json"), 1)
    assert (
        "Release coverage" in rows["translations"]["diagnostics"][-1]["reason"]
    )
    assert tree(project) == before
