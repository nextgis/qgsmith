# SPDX-License-Identifier: GPL-2.0-or-later

import json
import os
import shutil
import subprocess
from pathlib import Path
from zipfile import ZipFile

import pytest
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.features.build.builder import BuildError
from qgsmith.features.build.output import BuildDirectory
from qgsmith.features.build.publication import BuildPublication
from qgsmith.features.build.staging import StagedDelivery, stage_forms
from qgsmith.features.i18n.catalogs.project import analyze
from qgsmith.features.package.packager import (
    PackError,
    PackOptions,
    PluginPackager,
)
from qgsmith.features.plugin.installer import (
    InstallError,
    InstallOptions,
    PluginInstaller,
)
from qgsmith.features.project.context import ProjectLocator


@pytest.mark.parametrize(
    "command",
    [
        ("forms", "compile"),
        ("project", "build"),
        ("package", "build"),
        ("plugin", "install"),
    ],
)
@pytest.mark.parametrize("json_output", [False, True])
def test_cli_reports_confirmed_partial_build_paths(
    root, monkeypatch, command, json_output
):
    from qgsmith.infrastructure.filesystem.atomic import CommitError

    configure(root)
    actual = root / "build/maps/first.py"
    missing = actual.with_name("second.py")

    def fail(self, *args, **kwargs):
        actual.parent.mkdir(parents=True, exist_ok=True)
        actual.write_bytes(b"first result")
        raise CommitError(OSError("injected write failure"), [actual])

    monkeypatch.setattr(BuildPublication, "publish", fail)
    if command[0] == "forms":
        (root / "example.ui").write_text("<ui><class>Example</class></ui>")
        configure(root, '[tool.qgsmith.forms]\nfiles=["example.ui"]\n')
        monkeypatch.setattr(
            "qgsmith.features.build.builder.PluginBuilder.compile_forms",
            lambda *args, **kwargs: {
                Path("maps/first.py"): "first",
                Path("maps/second.py"): "second",
            },
        )
    args = ["--project", str(root), *command]
    if command[0] == "plugin":
        args += ["-o", str(root.parent / "profile")]
    if json_output:
        args.append("--json")
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 3, result.output
    assert actual.is_file() and not missing.exists()
    if json_output:
        assert json.loads(result.stdout)["data"]["updated"] == [str(actual)]
    else:
        assert f"Updated {actual}" in result.stdout
    assert not (root / "dist/maps-0.1.0.zip").exists()
    assert not (root.parent / "profile/maps").exists()


CONFIG = """[project]
name = "maps"
version = "1"
authors = [{name="Maps", email="maps@example.org"}]
[tool.qgsmith]
display-name = "Maps"
description = "Inspect maps."
about = "Inspect features."
requires-qgis = ">=3.40"
"""


@pytest.fixture
def root(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text(CONFIG)
    (project / "__init__.py").touch()
    return project


def configure(root, extra="", config=CONFIG):
    (root / "pyproject.toml").write_text(config + extra)
    return ProjectLocator().discover(root)


def tree(root):
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


@pytest.fixture
def incremental(root, monkeypatch):
    settings = """
[tool.qgsmith.forms]
files = ["panel.ui"]
[tool.qgsmith.resources]
files = ["icons.qrc"]
[[tool.qgsmith.resources.collections]]
name = "declared"
prefix = "/declared"
files = ["declared.svg"]
[tool.qgsmith.i18n]
files = ["ru.ts"]
"""
    (root / "assets/nested").mkdir(parents=True)
    (root / "assets/nested/icon.svg").write_bytes(b"first")
    (root / "declared.svg").write_bytes(b"first")
    (root / "icons.qrc").write_text(
        '<RCC><qresource prefix="/one"><file>assets</file></qresource></RCC>'
    )
    (root / "panel.ui").write_text(_UI.format("Title"))
    (root / "ru.ts").write_text(_TS.format("Первый"))
    calls = []
    tools = {}
    for name in ("pyuic6", "rcc", "lrelease", "lconvert"):
        tool = root / name
        tool.write_bytes(name.encode())
        tools[name] = tool
    monkeypatch.setattr(shutil, "which", lambda name: str(tools[name]))

    def run(command, **kwargs):
        name = command[0]
        if name == "pyuic6":
            calls.append("form")
            code = b"from PyQt6 import QtCore\ndef retranslateUi(): pass\n"
            return subprocess.CompletedProcess(command, 0, stdout=code)
        if name == "rcc":
            source = Path(command[-1])
            label = "qrc" if source.name == "icons.qrc" else "toml"
            calls.append(label)
            data = root / (
                "assets/nested/icon.svg" if label == "qrc" else "declared.svg"
            )
            code = f"from PySide6 import QtCore\n# {data.read_bytes()!r}\n"
            return subprocess.CompletedProcess(command, 0, stdout=code)
        if name == "lrelease":
            calls.append("qm")
            Path(command[-1]).write_bytes(Path(command[2]).read_bytes())
            return subprocess.CompletedProcess(command, 0, b"", b"")
        assert name == "lconvert"
        return subprocess.CompletedProcess(command, 0, kwargs["input"], b"")

    monkeypatch.setattr(subprocess, "run", run)
    return configure(root, settings), calls


def overwrite_without_touching_mtime(path, data):
    stat = path.stat()
    assert len(data) == stat.st_size
    path.write_bytes(data)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))


def test_shared_build_skips_qt_and_updates_copied_source(root, incremental):
    project, calls = incremental
    directory = BuildDirectory(project)
    module = root / "plugin.py"
    module.write_bytes(b"VALUE = 1\n")
    directory.build()
    assert calls == ["qm", "form", "qrc", "toml"]
    calls.clear()

    packager = PluginPackager(project)
    archive = packager.pack()
    assert calls == []
    first = archive.read_bytes()
    assert packager.pack().read_bytes() == first
    for editable in (False, True):
        target = PluginInstaller(project).install(
            InstallOptions(
                output=root.parent / f"profile-{editable}", editable=editable
            )
        )
        assert (target / "icons_rc.py").is_file()
    assert calls == []

    overwrite_without_touching_mtime(module, b"VALUE = 2\n")
    directory.build()
    assert (directory.root / "maps/plugin.py").read_bytes() == b"VALUE = 2\n"
    assert "form" not in calls and "qrc" not in calls and "toml" not in calls


@pytest.mark.parametrize(
    "relative, before, after, required",
    [
        ("assets/nested/icon.svg", b"first", b"other", "qrc"),
        ("declared.svg", b"first", b"other", "toml"),
        ("icons.qrc", b"/one", b"/two", "qrc"),
        ("panel.ui", b"Title", b"Other", "form"),
        ("ru.ts", "Первый".encode(), "Другой".encode(), "qm"),
        ("pyuic6", b"pyuic6", b"pyuic5", "form"),
        ("lconvert", b"lconvert", b"Lconvert", "qm"),
    ],
)
def test_generators_hash_inputs_and_tools(
    root, incremental, relative, before, after, required
):
    project, calls = incremental
    directory = BuildDirectory(project)
    directory.build()
    calls.clear()
    path = root / relative
    contents = path.read_bytes()
    assert before in contents
    contents = contents.replace(before, after)
    overwrite_without_touching_mtime(path, contents)
    directory.build()
    assert required in calls
    if required in {"qrc", "toml"}:
        assert calls == [required]


def test_toml_settings_and_force_invalidate_build(root, incremental):
    project, calls = incremental
    BuildDirectory(project).build()
    calls.clear()
    config = root / "pyproject.toml"
    overwrite_without_touching_mtime(
        config, config.read_bytes().replace(b'"/declared"', b'"/renamed!"')
    )
    project = ProjectLocator().at(root)
    directory = BuildDirectory(project)
    directory.build()
    assert "toml" in calls

    for rebuild in (
        lambda: directory.build(force=True),
        lambda: PluginPackager(project).pack(PackOptions(force=True)),
        lambda: PluginInstaller(project).install(
            InstallOptions(output=root.parent / "profile", force=True)
        ),
    ):
        calls.clear()
        rebuild()
        assert calls == ["qm", "form", "qrc", "toml"]


def test_qrc_directory_link_is_an_input(root, incremental):
    project, calls = incremental
    assets = root / "assets/nested"
    elsewhere = root / "external"
    assets.rename(elsewhere)
    try:
        assets.symlink_to(elsewhere, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks unavailable")
    directory = BuildDirectory(project)
    directory.build()
    calls.clear()

    overwrite_without_touching_mtime(elsewhere / "icon.svg", b"other")
    directory.build()

    assert calls == ["qrc"]
    assert b"other" in (directory.root / "maps/icons_rc.py").read_bytes()


def test_generator_cache_keeps_foreign_files_and_recovers(
    root, incremental, monkeypatch
):
    project, calls = incremental
    directory = BuildDirectory(project)
    directory.build()
    target = directory.root / "maps/icons_rc.py"
    foreign = target.with_name("notes.txt")
    foreign.write_bytes(b"untracked")
    target.unlink()
    calls.clear()
    directory.build()
    assert calls == ["qrc"]

    asset = root / "assets/nested/icon.svg"
    asset.write_bytes(b"crash")
    with monkeypatch.context() as patch:

        def fail(*args, **kwargs):
            raise OSError("injected receipt failure")

        patch.setattr(BuildPublication, "_save", fail)
        with pytest.raises(BuildError, match="injected receipt failure"):
            directory.build()
    assert b"crash" in target.read_bytes()
    calls.clear()
    directory.build()
    assert "qrc" in calls
    calls.clear()
    directory.build()
    assert calls == []

    overwrite_without_touching_mtime(
        target, target.read_bytes().replace(b"crash", b"alien")
    )
    with pytest.raises(BuildError, match="Unmanaged build file"):
        directory.build(force=True)
    assert b"alien" in target.read_bytes()
    settings = (
        (root / "pyproject.toml")
        .read_text()
        .replace('files = ["icons.qrc"]', "files = []")
    )
    (root / "pyproject.toml").write_text(settings)
    BuildDirectory(ProjectLocator().at(root)).build()
    assert (
        b"alien" in target.read_bytes()
        and foreign.read_bytes() == b"untracked"
    )


def test_identical_foreign_generated_file_cannot_supply_a_cache_hit(
    incremental,
):
    project, calls = incremental
    directory = BuildDirectory(project)
    directory.build()
    target = directory.root / "maps/icons_rc.py"
    foreign = target.with_name("replacement.py")
    shutil.copy2(target, foreign)
    foreign.replace(target)
    calls.clear()

    with pytest.raises(BuildError, match="Unmanaged build file"):
        directory.build()

    assert calls == ["qrc"]
    assert b"first" in target.read_bytes()


def test_receipt_without_fingerprints_rebuilds_once(incremental):
    project, calls = incremental
    directory = BuildDirectory(project)
    directory.build()
    receipt = project.build_receipt(directory.root)
    data = json.loads(receipt.read_bytes())
    del data["generators"]
    receipt.write_text(json.dumps(data))
    calls.clear()

    directory.build()
    assert calls == ["qm", "form", "qrc", "toml"]
    calls.clear()
    directory.build()
    assert calls == []


@pytest.mark.parametrize("group", ["project", "package"])
def test_cli_build_force_and_clean_respect_output_scope(
    root, incremental, group, monkeypatch
):
    project, calls = incremental
    output = root.parent / "alternate output"
    args = [
        "--project",
        str(root),
        group,
        "build",
        "-o",
        str(output),
        "--json",
    ]
    runner = CliRunner()
    first = runner.invoke(app, args)
    assert first.exit_code == 0, first.output
    build = (
        output
        if group == "project"
        else project.output_directory("build", "build")
    )
    target = build / "maps/icons_rc.py"
    foreign = target.with_name("notes.txt")
    foreign.write_bytes(b"user file")
    calls.clear()
    assert runner.invoke(app, args).exit_code == 0
    assert calls == []
    assert runner.invoke(app, [*args, "-f"]).exit_code == 0
    assert calls == ["qm", "form", "qrc", "toml"]
    unlink = Path.unlink
    removed = []

    def record_unlink(path, *args, **kwargs):
        unlink(path, *args, **kwargs)
        if path == target:
            assert not calls, (
                "Clean must remove the old file before generation"
            )
            removed.append(path)

    monkeypatch.setattr(Path, "unlink", record_unlink)
    calls.clear()
    result = runner.invoke(app, [*args, "--clean"])
    assert result.exit_code == 0, result.output
    assert removed == [target] and target.is_file()
    assert calls == ["qm", "form", "qrc", "toml"]
    assert foreign.read_bytes() == b"user file"
    other = root / ("build" if group == "project" else "dist")
    assert not other.exists()


@pytest.mark.parametrize(
    "scope, marker",
    [
        (".venv", ""),
        ("custom env", "pyvenv.cfg"),
        ("profiles", ""),
        ("custom profiles", "profiles.ini"),
        ("installed plugin", ".qgsmith-install.json"),
    ],
)
def test_clean_rebuild_rejects_protected_external_output(root, scope, marker):
    project = configure(root)
    protected = root.parent / scope
    output = protected / "build output"
    BuildDirectory(project, output).build()
    if marker:
        (protected / marker).touch()
    before = tree(protected)
    result = CliRunner().invoke(
        app,
        [
            "--project",
            str(root),
            "project",
            "build",
            "-o",
            str(output),
            "--clean",
        ],
    )
    assert result.exit_code == 1, result.output
    error = (
        "Build output is inside a Python environment"
        if marker == "pyvenv.cfg"
        else "Protected project settings, environment or installation"
    )
    assert error in result.stderr
    assert tree(protected) == before


def test_clean_rebuild_preserves_opencode_settings(root):
    scratch = root / ".opencode" / "scratch workspace"
    scratch.mkdir(parents=True)
    project_root = scratch / "plugin with spaces"
    project_root.mkdir()
    (project_root / "__init__.py").touch()
    project = configure(project_root)
    outputs = (
        (scratch / "build output", True),
        (project_root / ".opencode/settings", False),
        (root / ".opencode/settings", False),
    )
    for output, allowed in outputs:
        directory = BuildDirectory(project, output)
        directory.build()
        if allowed:
            directory.build(clean=True)
        else:
            before = tree(output)
            with pytest.raises(BuildError, match="Protected project settings"):
                directory.build(clean=True)
            assert tree(output) == before


def test_clean_rebuild_reports_removed_files_if_generator_fails(
    root, incremental, monkeypatch
):
    project, _ = incremental
    BuildDirectory(project).build()
    target = root / "build/maps/icons_rc.py"

    def fail(*args, **kwargs):
        assert not target.exists()
        raise ValueError("injected resource failure")

    monkeypatch.setattr(
        "qgsmith.features.resources.compiler.Collection.compile", fail
    )
    result = CliRunner().invoke(
        app, ["--project", str(root), "package", "build", "--clean", "--json"]
    )
    assert result.exit_code == 3, result.output
    data = json.loads(result.stdout)["data"]
    assert str(target) in data["removed"] and not data["updated"]
    assert "injected resource failure" in result.stderr
    assert not (root / "dist").exists()


def test_clean_rebuild_keeps_stale_editable_target(root, incremental):
    from qgsmith.features.project.editable_targets import EditableTargets

    project, _ = incremental
    BuildDirectory(project).build()
    target = root / "build/maps/icons_rc.py"
    pins = EditableTargets(root)
    with pins.locked():
        pins.pin([target])
    original = target.read_bytes()
    config = root / "pyproject.toml"
    config.write_text(
        config.read_text().replace('files = ["icons.qrc"]', "files = []")
    )
    result = CliRunner().invoke(
        app, ["--project", str(root), "project", "build", "--clean"]
    )
    assert result.exit_code == 0, result.output
    assert target.read_bytes() == original


def test_release_validates_cached_translations(incremental, monkeypatch):
    from qgsmith.features.i18n.checks.release import ReleasePolicy

    project, calls = incremental
    BuildDirectory(project).build()
    calls.clear()

    def reject(self, project):
        raise ValueError("Release policy rejected this catalog")

    monkeypatch.setattr(ReleasePolicy, "check", reject)
    with pytest.raises(BuildError, match="Release policy rejected"):
        PluginPackager(project).pack()
    assert calls == []
    assert not (project.root / "dist").exists()


def test_unindexed_pending_directory_preserves_foreign_files(root):
    project = configure(root)
    build = BuildDirectory(project)
    pending = project.build_receipt(build.root).with_suffix(".pending")
    pending.mkdir(parents=True)
    (pending / "0").write_bytes(b"foreign file 0")
    (pending / "index.tmp").write_bytes(b"foreign index")
    before = tree(pending)
    with pytest.raises(BuildError, match="Unconfirmed build publication"):
        build.build()
    assert tree(pending) == before


@pytest.mark.parametrize("name", ["20", "0.replace", "index.tmp", "0"])
def test_indexed_pending_preserves_unconfirmed_files(root, monkeypatch, name):
    project = configure(root)
    build = BuildDirectory(project)
    receipt = project.build_receipt(build.root)
    link = os.link

    def fail(source, target, *args, **kwargs):
        if Path(target) == receipt:
            raise OSError("receipt failure")
        return link(source, target, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", fail)
        with pytest.raises(BuildError, match="receipt failure"):
            build.build()
    pending = receipt.with_suffix(".pending")
    extra = pending / name
    if extra.exists():
        extra.unlink()
    extra.write_bytes(b"foreign bytes")
    before = tree(pending)
    with pytest.raises(
        BuildError, match="Unconfirmed file in build publication"
    ):
        build.build()
    assert tree(pending) == before
    assert not receipt.exists()


def test_interrupted_pending_preparation_can_retry(root, monkeypatch):
    project = configure(root)
    build = BuildDirectory(project)
    receipt = project.build_receipt(build.root)

    def fail(*args):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(BuildPublication, "_write_index", fail)
        with pytest.raises(KeyboardInterrupt):
            build.build()
    assert not receipt.with_suffix(".pending").exists()
    assert not (build.root / "maps/__init__.py").exists()
    assert not list(build.root.glob("*.prepare-*"))
    build.build()


def test_preparation_failure_preserves_unconfirmed_file(root, monkeypatch):
    project = configure(root)
    build = BuildDirectory(project)
    injected = []

    def fail(self, work, records, prepared):
        path = work / "index.tmp"
        path.write_bytes(b"foreign file during preparation")
        injected.append(path)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(BuildPublication, "_write_index", fail)
        with pytest.raises(KeyboardInterrupt):
            build.build()
    assert len(injected) == 1
    assert tree(injected[0].parent) == {
        "index.tmp": b"foreign file during preparation",
    }
    build.build()
    assert injected[0].read_bytes() == b"foreign file during preparation"


def test_interrupted_pending_cleanup_can_retry(root, monkeypatch):
    project = configure(root)
    build = BuildDirectory(project)
    receipt = project.build_receipt(build.root)
    original_unlink = Path.unlink

    cleaned = []

    def fail(path, *args, **kwargs):
        if (
            path.name.isdecimal()
            and path.parent.name == ".qgsmith-maps.pending"
        ):
            if cleaned:
                raise KeyboardInterrupt
            cleaned.append(path)
        return original_unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", fail)
        with pytest.raises(KeyboardInterrupt):
            build.build()
    assert receipt.exists()
    assert (receipt.with_suffix(".pending") / "index.json").is_file()
    assert len(cleaned) == 1 and not cleaned[0].exists()
    (root / "__init__.py").write_text("# next version\n")
    build.build()
    assert not receipt.with_suffix(".pending").exists()
    assert (build.root / "maps/__init__.py").read_text() == "# next version\n"


def test_cleanup_after_retiring_pending_name_does_not_block_retry(
    root, monkeypatch
):
    project = configure(root)
    build = BuildDirectory(project)
    pending = project.build_receipt(build.root).with_suffix(".pending")
    unlink = Path.unlink
    retained = []

    def interrupt(path, *args, **kwargs):
        if (
            path.name == "index.json"
            and ".cleanup-" in path.parent.parent.name
        ):
            extra = path.parent / "0"
            extra.write_bytes(b"foreign file during cleanup")
            retained.append(extra)
            raise KeyboardInterrupt
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", interrupt)
        with pytest.raises(KeyboardInterrupt):
            build.build()
    assert not pending.exists()
    assert len(retained) == 1
    build.build()
    assert retained[0].read_bytes() == b"foreign file during cleanup"


@pytest.mark.parametrize(
    "name",
    ["../victim", "nested/victim", ".", "C:\\victim", "CON", "absolute"],
)
@pytest.mark.parametrize("operation", ["install", "uninstall"])
def test_installation_rejects_unsafe_name_before_touching_destination(
    root, name, operation
):
    parent = root.parent / "profile"
    parent.mkdir()
    for folder in (parent / "nested/victim", root.parent / "victim"):
        folder.mkdir(parents=True)
        (folder / "keep.txt").write_text("user data")
    before = tree(root.parent)
    value = str(root.parent / "victim") if name == "absolute" else name
    project = configure(
        root, config=CONFIG.replace('"maps"', json.dumps(value), 1)
    )
    installer = PluginInstaller(project)
    with pytest.raises(InstallError, match="plugin package name"):
        getattr(installer, operation)(
            InstallOptions(output=parent, force=True)
        )
    before["project/pyproject.toml"] = (root / "pyproject.toml").read_bytes()
    assert tree(root.parent) == before


def test_uninstall_rejects_link_outside_selected_plugin_directory(root):
    destination = root.parent / "profile"
    victim = root.parent / "victim"
    destination.mkdir()
    victim.mkdir()
    (victim / "keep.txt").write_text("user data")
    link = destination / "maps"
    try:
        link.symlink_to(victim, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlinks unavailable")
    with pytest.raises(InstallError, match="Unsafe plugin destination"):
        PluginInstaller(configure(root)).uninstall(
            InstallOptions(output=destination), confirm=lambda path: True
        )
    assert link.is_symlink() and (victim / "keep.txt").exists()


@pytest.mark.parametrize("keep_b", [False, True])
@pytest.mark.parametrize("previous_b", [False, True])
def test_partial_build_never_claims_unwritten_b(
    root, monkeypatch, keep_b, previous_b
):
    build = root / "build/maps"
    (root / "a.txt").write_bytes(b"new a")
    (root / "b.txt").write_bytes(b"new b")
    entries = [
        f'{{source="{name}.txt", target="{name}.txt"}}' for name in "ab"
    ]
    config = "[tool.qgsmith.build]\nfiles=[{}]\n"
    project = configure(root, config.format(",".join(entries)))
    if previous_b:
        (root / "b.txt").write_bytes(b"foreign file")
        BuildDirectory(project).build()
        (build / "b.txt").unlink()
        (root / "b.txt").write_bytes(b"new b")
    link = os.link

    def fail(source, target, *args, **kwargs):
        if Path(target) == build / "b.txt":
            assert (build / "a.txt").read_bytes() == b"new a"
            raise OSError("injected publication failure")
        return link(source, target, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", fail)
        with pytest.raises(BuildError, match="injected publication failure"):
            BuildDirectory(project).build()
    assert not (build / "b.txt").exists()
    (root / "a.txt").write_bytes(b"recovered a")
    (build / "b.txt").write_bytes(b"foreign file")
    project = configure(
        root, config.format(",".join(entries if keep_b else entries[:1]))
    )
    if keep_b:
        with pytest.raises(BuildError, match="Unmanaged build file.*b.txt"):
            BuildDirectory(project).build()
    else:
        BuildDirectory(project).build()
        assert (build / "a.txt").read_bytes() == b"recovered a"
    assert (build / "b.txt").read_bytes() == b"foreign file"


def test_partial_build_retries_in_place_when_unwritten_path_is_still_empty(
    root, monkeypatch
):
    (root / "b.txt").write_bytes(b"new b")
    project = configure(
        root, '[tool.qgsmith.build]\nfiles=[{source="b.txt", target="b.txt"}]'
    )
    directory = BuildDirectory(project)
    target = directory.root / "maps/b.txt"
    link = os.link

    def fail(source, destination, *args, **kwargs):
        if Path(destination) == target:
            raise OSError("injected publication failure")
        return link(source, destination, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", fail)
        with pytest.raises(BuildError, match="injected publication failure"):
            directory.build()
    directory.build()
    assert target.read_bytes() == b"new b"


def test_build_recovers_owned_files_after_keyboard_interrupt(
    root, monkeypatch
):
    project = configure(root)
    directory = BuildDirectory(project)
    target = directory.root / "maps/__init__.py"
    link = os.link

    def interrupt(source, destination, *args, **kwargs):
        link(source, destination, *args, **kwargs)
        if Path(destination) == target:
            raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", interrupt)
        with pytest.raises(KeyboardInterrupt):
            directory.build()
    assert target.exists()
    (root / "__init__.py").write_text("# next version\n")
    directory.build()
    assert target.read_text() == "# next version\n"


def test_build_recovers_when_receipt_write_fails_after_publication(
    root, monkeypatch
):
    project = configure(root)
    directory = BuildDirectory(project)
    receipt = project.build_receipt(directory.root)
    link = os.link

    def fail(source, destination, *args, **kwargs):
        if Path(destination) == receipt:
            raise OSError("injected receipt failure")
        return link(source, destination, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", fail)
        with pytest.raises(BuildError, match="injected receipt failure"):
            directory.build()
    assert not receipt.exists()
    assert (directory.root / "maps/metadata.txt").is_file()
    directory.build()


def test_identical_replacement_of_previously_owned_path_is_not_adopted(root):
    project = configure(root)
    directory = BuildDirectory(project)
    directory.build()
    target = directory.root / "maps/__init__.py"
    external = target.with_name("external.py")
    external.write_bytes(target.read_bytes())
    external.replace(target)
    with pytest.raises(BuildError, match="Unmanaged build file"):
        directory.build()
    assert target.read_bytes() == b""


def test_receipt_recovery_does_not_adopt_identical_unpublished_file(
    root, monkeypatch
):
    (root / "b.txt").write_bytes(b"identical")
    project = configure(
        root, '[tool.qgsmith.build]\nfiles=[{source="b.txt", target="b.txt"}]'
    )
    directory = BuildDirectory(project)
    target = directory.root / "maps/b.txt"
    receipt = project.build_receipt(directory.root)
    link = os.link

    def fail(source, destination, *args, **kwargs):
        if Path(destination) in {target, receipt}:
            raise OSError("injected write failure")
        return link(source, destination, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "link", fail)
        with pytest.raises(BuildError, match="injected write failure"):
            directory.build()
    target.write_bytes(b"identical")
    with pytest.raises(BuildError, match="Unmanaged build file.*b.txt"):
        directory.build()
    BuildDirectory(configure(root)).build()
    assert target.read_bytes() == b"identical"


def test_crashed_writer_releases_lock_but_live_writer_is_excluded(root):
    import sys

    project = configure(root)
    directory = BuildDirectory(project)
    script = """
import os, sys
from pathlib import Path
from qgsmith.features.build.output import BuildDirectory
from qgsmith.features.project.context import ProjectLocator
project = ProjectLocator().discover(Path(sys.argv[1]))
link = os.link
def crash(source, target, *args, **kwargs):
    link(source, target, *args, **kwargs)
    if Path(target).name == '__init__.py':
        print('locked', flush=True)
        sys.stdin.readline()
        os._exit(47)
os.link = crash
BuildDirectory(project).build()
"""
    env = {
        **os.environ,
        "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
    }
    with subprocess.Popen(
        [sys.executable, "-c", script, str(root)],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        try:
            assert process.stdout.readline().strip() == "locked"
            with pytest.raises(BuildError, match="locked"):
                directory.build()
        finally:
            process.communicate("exit\n", timeout=10)
    assert process.returncode == 47
    directory.build()


def test_legacy_directory_lock_is_not_removed_without_owner_evidence(root):
    project = configure(root)
    directory = BuildDirectory(project)
    lock = project.build_receipt(directory.root).with_suffix(".lock")
    lock.mkdir(parents=True)
    with pytest.raises(
        BuildError, match="Legacy build lock has no owner information"
    ):
        directory.build()
    assert lock.is_dir()


@pytest.mark.parametrize(
    "version,files",
    [
        (1, ["maps/__init__.py"]),
        (1, {"maps/__init__.py": "0" * 64}),
        (2, {"maps/__init__.py": "0" * 64}),
    ],
)
def test_legacy_or_invalid_receipt_leaves_existing_build_untouched(
    root, version, files
):
    project = configure(root)
    directory = BuildDirectory(project)
    destination = directory.root / "maps"
    destination.mkdir(parents=True)
    (destination / "__init__.py").touch()
    (destination / "metadata.txt").write_text("older build")
    project.build_receipt(directory.root).write_text(
        json.dumps(
            {
                "version": version,
                "project": str(root),
                "files": files,
            }
        )
    )
    with pytest.raises(
        BuildError, match="Legacy build.*different|Invalid build receipt"
    ):
        directory.build()
    assert (destination / "metadata.txt").read_text() == "older build"
    assert (
        json.loads(project.build_receipt(directory.root).read_text())[
            "version"
        ]
        == version
    )


def test_legacy_receipt_does_not_authorize_mutating_unproven_file(root):
    project = configure(root)
    build = BuildDirectory(project)
    payload = build.root / "maps"
    payload.mkdir(parents=True)
    foreign = payload / "b.txt"
    foreign.write_bytes(b"foreign file")
    project.build_receipt(build.root).write_text(
        json.dumps(
            {
                "version": 1,
                "project": str(root),
                "files": ["maps/b.txt"],
            }
        )
    )
    build.build()
    assert foreign.read_bytes() == b"foreign file"


def test_managed_stale_file_reused_as_input_is_not_deleted(root):
    (root / "data.txt").write_bytes(b"input")
    config = '[tool.qgsmith.build]\nfiles=[{{source="{}", target="{}"}}]\n'
    project = configure(root, config.format("data.txt", "old.txt"))
    BuildDirectory(project).build()
    project = configure(root, config.format("build/maps/old.txt", "new.txt"))
    BuildDirectory(project).build()
    BuildDirectory(project).build()
    assert (root / "build/maps/old.txt").read_bytes() == b"input"
    assert (root / "build/maps/new.txt").read_bytes() == b"input"


@pytest.mark.parametrize("group", ["project", "package"])
def test_prune_preserves_target_of_external_editable_install(root, group):
    (root / "data.txt").write_bytes(b"input")
    config = '[tool.qgsmith.build]\nfiles=[{{source="{}", target="{}"}}]\n'
    BuildDirectory(
        configure(root, config.format("data.txt", "old.txt"))
    ).build()
    project = configure(root, config.format("build/maps/old.txt", "new.txt"))
    try:
        link = (
            PluginInstaller(project).install(
                InstallOptions(
                    output=root.parent / "external plugins", editable=True
                )
            )
            / "new.txt"
        )
    except InstallError as error:
        if os.name == "nt" and "symbolic" in str(error).lower():
            pytest.skip(str(error))
        raise
    assert link.is_symlink() and link.read_bytes() == b"input"
    configure(root)
    args = ["--project", str(root), group, "build"]
    if group == "package":
        args.append("--force")
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert link.is_symlink() and link.read_bytes() == b"input"


def test_build_rejects_replacing_its_input_before_any_output_changes(root):
    (root / "data.txt").write_bytes(b"input")
    begin = "[tool.qgsmith.build]\nfiles=["
    original = '{source="data.txt", target="old.txt"}'
    project = configure(root, f"{begin}{original}]")
    directory = BuildDirectory(project)
    directory.build()
    before = tree(directory.root)
    reused = '{source="build/maps/old.txt", target="new.txt"}'
    project = configure(root, f"{begin}{original},{reused}]")
    with pytest.raises(
        BuildError, match="Build output would overwrite a build input"
    ):
        BuildDirectory(project).build()
    assert tree(directory.root) == before


@pytest.mark.parametrize("layout", ["flat", "src", "excluded"])
@pytest.mark.parametrize("operation", ["build", "pack", "install", "editable"])
def test_missing_plugin_entrypoint_never_writes_outputs(
    root, layout, operation
):
    extra = 'exclude-files = ["__init__.py"]\n' if layout == "excluded" else ""
    if layout != "excluded":
        (root / "__init__.py").unlink()
    if layout == "src":
        (root / "src").mkdir()
    project = configure(root, extra)
    destination = root.parent / "profile"
    with pytest.raises(BuildError, match="__init__.py"):
        if operation == "build":
            BuildDirectory(project).build()
        elif operation == "pack":
            PluginPackager(project).pack()
        else:
            PluginInstaller(project).install(
                InstallOptions(
                    output=destination, editable=operation == "editable"
                )
            )
    assert not (root / "build").exists()
    assert not (root / "dist").exists()
    assert not destination.exists()


def test_discovery_accepts_explicit_source_before_plugin_exists(root):
    project = configure(root, '[tool.qgsmith.build]\nsource="src/maps"\n')
    assert project.source_root == root / "src/maps"
    assert project.workspace_source_path == "${workspaceFolder}/src"


@pytest.mark.parametrize(
    "dependency",
    ["mapping", "rcc", "toml", "metadata", "metadata-ru", "symlink"],
)
def test_archive_input_conflict_preserves_previous_build_and_archive(
    root, dependency
):
    project = configure(root)
    archive = PluginPackager(project).pack()
    previous = archive.read_bytes()
    (root / "__init__.py").write_text("# changed source\n")
    before = tree(root / "build")
    config = {
        "mapping": "[tool.qgsmith.build]\n"
        'files=[{source="dist/maps-1.zip", target="data.zip"}]',
        "rcc": '[tool.qgsmith.resources]\nfiles=["icons.qrc"]',
        "toml": "[[tool.qgsmith.resources.collections]]\n"
        'name="icons"\nfiles=["dist/maps-1.zip"]',
        "metadata": "",
        "metadata-ru": "[tool.qgsmith.locales.ru]\n"
        'about={file="dist/maps-1.zip"}',
        "symlink": "[tool.qgsmith.build]\n"
        'files=[{source="archive-link.zip", target="data.zip"}]',
    }[dependency]
    if dependency == "rcc":
        (root / "icons.qrc").write_text(
            "<RCC><qresource><file>dist/maps-1.zip</file></qresource></RCC>"
        )
    if dependency == "symlink":
        try:
            (root / "archive-link.zip").symlink_to(archive)
        except OSError:
            pytest.skip("File symlinks unavailable")
    original_config = (
        CONFIG.replace(
            'about = "Inspect features."', 'about = {file="dist/maps-1.zip"}'
        )
        if dependency == "metadata"
        else CONFIG
    )
    project = configure(root, config, config=original_config)
    with pytest.raises(
        PackError, match="Archive would overwrite a build input"
    ):
        PluginPackager(project).pack()
    assert tree(root / "build") == before
    assert archive.read_bytes() == previous


def test_archive_writer_failure_cleans_actual_temporary_zip(root, monkeypatch):
    packager = PluginPackager(configure(root))
    archive = packager.pack()
    previous = archive.read_bytes()
    actual = []

    def fail(self, *args, **kwargs):
        temporary = Path(self.filename)
        assert temporary.is_file() and temporary != archive
        actual.append(temporary)
        raise OSError("injected ZIP write failure")

    monkeypatch.setattr(ZipFile, "writestr", fail)
    with pytest.raises(OSError, match="injected ZIP write failure"):
        packager.pack()
    assert len(actual) == 1 and not actual[0].exists()
    assert archive.read_bytes() == previous


def test_asset_glob_ignores_builds_and_archives_across_rebuilds(root):
    settings = '[tool.qgsmith.build]\noutput="."\n'
    old_build = BuildDirectory(configure(root, settings))
    old_build.build()
    default_archive = PluginPackager(configure(root)).pack()
    external_archive = PluginPackager(configure(root)).pack(
        PackOptions(output=root / "another-dist")
    )
    (root / "example.zip").touch()
    (root / "keep.svg").touch()
    project = configure(
        root,
        '[tool.qgsmith.build]\noutput="generated"\n'
        'files=[{source="**/*", target="data"}]\n'
        '[tool.qgsmith.package]\noutput="artifacts"\n',
    )
    build = BuildDirectory(project, root / "custom")
    for folder in ("generated", "custom", "artifacts"):
        (root / folder).mkdir()
        (root / folder / "ignore.svg").touch()
    # Build publication state must be ignored even by an explicit dot glob.
    project.qgsmith_settings["build"]["files"].append(
        {"source": ".qgsmith-*", "target": "state"}
    )

    first, _ = build.build()
    second, _ = build.build()

    assert first.mapping == second.mapping
    assert first.mapping[Path("maps/data/keep.svg")] == root / "keep.svg"
    assert first.mapping[Path("maps/data/example.zip")] == root / "example.zip"
    assert {default_archive, external_archive}.isdisjoint(first.inputs)
    assert not any(
        path.relative_to(root).parts[0]
        in {"maps", "build", "generated", "custom", "artifacts"}
        for path in first.mapping.values()
    )
    assert not any("state" in path.parts for path in first.mapping)


def test_shared_exclusion_matches_zero_or_more_subdirectories(root):
    (root / "__init__.py").unlink()
    source = root / "src/maps"
    (source / "nested").mkdir(parents=True)
    (source / "__init__.py").touch()
    for path in (source, source / "nested"):
        (path / "generated.py").write_text("INVALID(")
    project = configure(root, 'exclude-files=["src/maps/**/generated.py"]\n')
    assert analyze(project).complete
    with ZipFile(PluginPackager(project).pack()) as archive:
        assert not any(
            name.endswith("generated.py") for name in archive.namelist()
        )


@pytest.mark.parametrize("interrupted", [False, True])
@pytest.mark.parametrize("old_output", ["out1", "."])
def test_old_flat_build_is_ignored_by_build_and_i18n(
    root, monkeypatch, interrupted, old_output
):
    module = root / "old.py"
    module.write_text("old = True\n")
    settings = '[tool.qgsmith.build]\noutput="{}"\n'
    project = configure(root, settings.format(old_output))
    directory = BuildDirectory(project)
    receipt = project.build_receipt(directory.root)
    pending = receipt.with_suffix(".pending")
    if interrupted:
        link = os.link

        def fail(source, target, *args, **kwargs):
            if Path(target) == receipt:
                raise OSError("receipt failure")
            return link(source, target, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(os, "link", fail)
            with pytest.raises(BuildError, match="receipt failure"):
                directory.build()
        assert (pending / "index.json").is_file() and not receipt.exists()
    else:
        directory.build()
        assert receipt.is_file() and not pending.exists()
    old_module = directory.root / "maps/old.py"
    assert old_module.is_file()
    old_module.write_text(_TEXT_SOURCE)
    old_package = old_module.parent
    before = tree(old_package)
    state_before = tree(pending) if interrupted else receipt.read_bytes()
    module.unlink()
    project = configure(root, settings.format("out2"))
    extraction = analyze(project)
    assert extraction.complete and not extraction.messages
    build, _ = BuildDirectory(project).build()
    assert not any(path.is_relative_to(old_package) for path in build.inputs)
    assert tree(old_package) == before
    state_after = tree(pending) if interrupted else receipt.read_bytes()
    assert state_after == state_before


@pytest.mark.parametrize(
    "marker, version, files",
    [
        ("receipt", 3, {"maps/__init__.py": "invalid identity"}),
        ("pending", 1, [["maps/__init__.py", [0, 0, 0, "0" * 64], False]]),
        ("pending", 2, []),
        ("pending", 2, [["other.py", [0, 0, 0, "0" * 64], False]]),
    ],
)
def test_invalid_build_state_does_not_hide_sources(
    root, marker, version, files
):
    project = configure(root, '[tool.qgsmith.build]\nsource="."\n')
    folder = root / "earlier/maps"
    folder.mkdir(parents=True)
    module = folder / "custom.py"
    module.write_text(_TEXT_SOURCE)
    receipt = project.build_receipt(folder.parent)
    path = (
        receipt
        if marker == "receipt"
        else receipt.with_suffix(".pending") / "index.json"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"project": str(root), "version": version, "files": files})
    )

    assert not project.is_build_package(folder)
    assert module in analyze(project).inputs
    before = tree(folder.parent)
    with pytest.raises(BuildError, match="Invalid build"):
        BuildDirectory(project, folder.parent).build()
    lock = receipt.with_suffix(".lock").name
    assert tree(folder.parent) == before | {lock: b""}


def test_catalog_glob_ignores_old_flat_build(root):
    settings = '[tool.qgsmith.build]\nsource="."\noutput="{}"\n'
    BuildDirectory(configure(root, settings.format("out1"))).build()
    (root / "out1/maps/ru.ts").write_text("not a catalog")
    (root / "ru.ts").write_text('<TS version="2.1" language="ru"/>')
    project = configure(
        root,
        settings.format("out2") + '[tool.qgsmith.i18n]\nfiles=["**/*.ts"]\n',
    )
    result = analyze(project, catalog_action="compare")
    assert result.complete, result.errors()
    assert set(result.catalogs.snapshots) == {"ru.ts"}


_UI = (
    '<ui version="4.0"><class>Panel</class>'
    '<widget class="QWidget" name="Panel"><property name="windowTitle">'
    '<string notr="true">{}</string></property></widget></ui>'
)
_TS = (
    '<TS version="2.1" language="ru"><context><name>Test</name><message>'
    "<source>Title</source><translation>{}</translation>"
    "</message></context></TS>"
)
_TEXT_SOURCE = (
    "from qgis.PyQt.QtCore import QCoreApplication\n"
    'QCoreApplication.translate("Test", "Title")\n'
)


@pytest.mark.skipif(
    not shutil.which("lrelease") or not shutil.which("lconvert"),
    reason="Qt Linguist required",
)
@pytest.mark.parametrize("pack_first", [True, False])
def test_explicit_i18n_output_at_build_root_has_independent_state(
    root, monkeypatch, pack_first
):
    (root / "__init__.py").unlink()
    source = root / "src/maps"
    source.mkdir(parents=True)
    (source / "__init__.py").write_text(_TEXT_SOURCE)
    catalog = source / "ru.ts"
    catalog.write_text(_TS.format("Первый"))
    project = configure(
        root, '[tool.qgsmith.i18n]\nfiles=["src/maps/ru.ts"]\n'
    )
    monkeypatch.chdir(root)
    packager = PluginPackager(project)
    build = root / "build"
    if pack_first:
        packager.pack()
    package_before = tree(build / "maps")

    def compile_standalone():
        result = CliRunner().invoke(app, ["i18n", "compile", "-o", "build"])
        assert result.exit_code == 0, result.output

    compile_standalone()
    assert tree(build / "maps") == package_before
    standalone = build / "ru.qm"
    standalone_before = standalone.read_bytes()
    standalone_manifest = (build / "i18n/catalogs.json").read_bytes()
    with ZipFile(packager.pack()) as archive:
        assert archive.read("maps/ru.qm") == standalone_before
    assert standalone.read_bytes() == standalone_before
    assert (build / "i18n/catalogs.json").read_bytes() == standalone_manifest

    catalog.write_text(_TS.format("Второй"))
    compile_standalone()
    standalone_after = standalone.read_bytes()
    assert standalone_after != standalone_before
    assert (build / "maps/ru.qm").read_bytes() == standalone_before
    with ZipFile(packager.pack()) as archive:
        assert archive.read("maps/ru.qm") == standalone_after
    assert standalone.read_bytes() == standalone_after


@pytest.mark.skipif(not shutil.which("pyuic6"), reason="Qt Designer required")
def test_standalone_form_and_pack_share_ownership(root):
    form = root / "panel.ui"
    form.write_text(_UI.format("First title"))
    project = configure(root, '[tool.qgsmith.forms]\nfiles=["panel.ui"]\n')
    stage_forms(project)
    packager = PluginPackager(project)
    packager.pack()
    form.write_text(_UI.format("Second title"))
    with ZipFile(packager.pack()) as archive:
        assert b"Second title" in archive.read("maps/ui_panel.py")


@pytest.mark.skipif(
    not shutil.which("lrelease") or not shutil.which("lconvert"),
    reason="Qt Linguist required",
)
@pytest.mark.parametrize("foreign", [None, "different", "identical"])
def test_i18n_compile_and_pack_share_ownership_without_adopting_foreign_qm(
    root, foreign
):
    (root / "__init__.py").write_text(_TEXT_SOURCE)
    catalog = root / "ru.ts"
    catalog.write_text(_TS.format("Первый"))
    project = configure(root, '[tool.qgsmith.i18n]\nfiles=["ru.ts"]\n')
    packager = PluginPackager(project)
    stage = StagedDelivery(project, None, None, None)
    qm = root / "build/maps/ru.qm"
    if foreign is None:
        packager.pack()
        before = qm.read_bytes()
        catalog.write_text(_TS.format("Второй"))
        stage.compile("lrelease")
        second = qm.read_bytes()
        assert before != second
        catalog.write_text(_TS.format("Третий"))
        with ZipFile(packager.pack()) as archive:
            assert archive.read("maps/ru.qm") != second
        return

    if foreign == "identical":
        packager.pack()
        identical = qm.read_bytes()
        shutil.rmtree(root / "build")
        qm.parent.mkdir(parents=True)
        qm.write_bytes(identical)
    else:
        qm.parent.mkdir(parents=True)
        qm.write_bytes(b"foreign file")
    before = qm.read_bytes()
    with pytest.raises(
        (ValueError, BuildError), match="Unmanaged build file.*ru.qm"
    ):
        stage.compile("lrelease")
    with pytest.raises(
        (ValueError, BuildError), match="Unmanaged build file.*ru.qm"
    ):
        packager.pack()
    assert qm.read_bytes() == before


def test_generator_globs_ignore_old_flat_build(root):
    config = """[tool.qgsmith.build]
source="."
output="out1"
files=[
    {source="panel.ui", target="panel.ui"},
    {source="icons.qrc", target="icons.qrc"},
    {source="asset.svg", target="asset.svg"},
]
"""
    (root / "panel.ui").write_text(_UI.format("Title"))
    (root / "icons.qrc").write_text("<RCC/>")
    (root / "asset.svg").write_text("<svg/>")
    BuildDirectory(configure(root, config)).build()
    before = tree(root / "out1")
    project = configure(
        root,
        config.replace("out1", "out2")
        + """
[tool.qgsmith.forms]
files=["**/*.ui"]
[tool.qgsmith.resources]
files=["**/*.qrc"]
[[tool.qgsmith.resources.collections]]
name="assets"
files=["**/*.svg"]
""",
    )
    from qgsmith.features.forms.compiler import form_targets
    from qgsmith.features.resources.compiler import collections

    assert form_targets(project) == [(Path("ui_panel.py"), root / "panel.ui")]
    qrc, declared = collections(project)
    assert qrc.qrc == root / "icons.qrc"
    assert [entry.source for entry in declared.entries] == [root / "asset.svg"]
    assert tree(root / "out1") == before


@pytest.mark.parametrize("standalone", [False, True])
def test_qm_target_in_python_cache_is_rejected_before_publication(
    root, standalone
):
    (root / "sub/__pycache__").mkdir(parents=True)
    (root / "sub/__pycache__/ru.ts").write_text(_TS.format("Первый"))
    project = configure(
        root, '[tool.qgsmith.i18n]\nfiles=["sub/__pycache__/ru.ts"]\n'
    )
    with pytest.raises((ValueError, BuildError), match="__pycache__"):
        if standalone:
            StagedDelivery(project, None, None, None).compile("lrelease")
        else:
            BuildDirectory(project).build()
    assert not (root / "build").exists()


@pytest.mark.parametrize("operation", ["build", "forms", "i18n"])
def test_generator_rejects_cache_in_output_root(root, operation):
    project = configure(
        root, '[tool.qgsmith.build]\noutput="out/__pycache__"\n'
    )
    with pytest.raises((ValueError, BuildError), match="__pycache__"):
        if operation == "build":
            BuildDirectory(project).build()
        elif operation == "forms":
            stage_forms(project)
        else:
            StagedDelivery(project, None, None, None).compile("lrelease")
    assert not (root / "out").exists()


@pytest.mark.parametrize(
    "operation", ["build", "explicit-build", "forms", "i18n", "explicit-i18n"]
)
def test_generator_rejects_python_environment_before_writing(root, operation):
    environment = root / "environment"
    environment.mkdir()
    (environment / "pyvenv.cfg").write_text("home = /python\n")
    (root / "panel.ui").write_text(_UI.format("Title"))
    project = configure(
        root,
        '[tool.qgsmith.build]\noutput="environment/staging"\n'
        '[tool.qgsmith.forms]\nfiles=["panel.ui"]\n',
    )
    before = sorted(root.rglob("*"))
    with pytest.raises((ValueError, BuildError), match="Python environment"):
        if operation in ("build", "explicit-build"):
            output = (
                environment / "manual"
                if operation == "explicit-build"
                else None
            )
            BuildDirectory(project, output).build()
        elif operation == "forms":
            stage_forms(project)
        else:
            output = (
                Path("environment/manual")
                if operation == "explicit-i18n"
                else None
            )
            StagedDelivery(project, output, None, None).compile("unneeded")
    assert sorted(root.rglob("*")) == before
    assert tree(environment) == {"pyvenv.cfg": b"home = /python\n"}


@pytest.mark.parametrize("component", ["forms", "resources"])
@pytest.mark.parametrize("explicit", [True, False])
def test_generator_cannot_target_python_cache(root, component, explicit):
    source = root / "sub/__pycache__" if not explicit else root
    source.mkdir(parents=True, exist_ok=True)
    path = source / ("widget.ui" if component == "forms" else "icons.qrc")
    path.write_text("<ui/>" if component == "forms" else "<RCC/>")
    relative = path.relative_to(root).as_posix()
    config = f'[tool.qgsmith.{component}]\nfiles=["{relative}"]\n'
    if explicit:
        config += 'output="sub/__pycache__/nested"\n'
    with pytest.raises(BuildError, match="__pycache__"):
        BuildDirectory(configure(root, config)).build()
    assert not (root / "build").exists()


def test_src_package_is_counted_once_but_real_ambiguity_is_reported(root):
    (root / "__init__.py").unlink()
    (root / "src").mkdir()
    (root / "src/__init__.py").touch()
    config = CONFIG.replace('"maps"', '"src"', 1)
    assert configure(root, config=config).source_root == root / "src"
    (root / "__init__.py").touch()
    with pytest.raises(ValueError, match=r"Multiple Python packages: src, \."):
        configure(root, config=config)


@pytest.mark.skipif(
    not shutil.which("pyuic6") or not shutil.which("rcc"),
    reason="Qt generators required",
)
def test_form_registers_both_qrcs_with_same_stem(root):
    for name in "ab":
        (root / name).mkdir()
        (root / name / "sample.txt").write_text(name)
        (root / name / "icons.qrc").write_text(
            f'<RCC><qresource prefix="/{name}">'
            "<file>sample.txt</file></qresource></RCC>"
        )
    (root / "panel.ui").write_text(
        '<ui version="4.0"><class>Panel</class>'
        '<widget class="QWidget" name="Panel"/>'
        '<resources><include location="a/icons.qrc"/>'
        '<include location="b/icons.qrc"/></resources></ui>'
    )
    project = configure(
        root,
        '[tool.qgsmith.forms]\nfiles=["panel.ui"]\n'
        '[tool.qgsmith.resources]\nfiles=["a/icons.qrc", "b/icons.qrc"]\n',
    )
    result, output = BuildDirectory(project).build()
    code = result.resources[Path("maps/ui_panel.py")]
    assert "from .a import icons_rc" in code
    assert "from .b import icons_rc" in code
    if python := os.getenv("QGSMITH_QGIS_PYTHON"):
        subprocess.run(
            [
                python,
                "-c",
                "from maps import ui_panel\n"
                "from qgis.PyQt.QtCore import QFile\n"
                'assert QFile.exists(":/a/sample.txt")\n'
                'assert QFile.exists(":/b/sample.txt")',
            ],
            cwd=output,
            check=True,
        )
