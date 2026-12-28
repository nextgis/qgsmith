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
from qgsmith.features.package.packager import PackError, PluginPackager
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
        monkeypatch.setattr(
            "qgsmith.features.build.staging.compile_forms",
            lambda project: {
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
