# SPDX-License-Identifier: GPL-2.0-or-later

from pathlib import Path

import pytest

from qgsmith.features.plugin.installer import (
    InstallError,
    InstallOptions,
    PluginInstaller,
)
from qgsmith.features.project.configuration import (
    Configuration,
    ConfigurationCache,
    QgisTarget,
)
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.qgis.models import (
    QgisCommand,
    QgisEnvironment,
)


def _project(tmp_path: Path) -> ProjectContext:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "pyproject.toml").write_text(
        "[project]\n"
        "name = 'my-plugin'\n"
        "version = '0.1.0'\n"
        "keywords = ['qgis', 'test']\n"
        "readme = 'README.md'\n"
        "license = { file = 'LICENSE' }\n"
        "authors = [{ name = 'Alice', email = 'alice@example.com' }]\n"
        "\n"
        "[tool.qgsmith]\n"
        "display-name = 'my-plugin'\n"
        "description = 'A test plugin'\n"
        "about = 'Details'\n"
        "requires-qgis = '>=3.40,<5'\n"
        "category = 'Web'\n",
        encoding="utf-8",
    )
    (tmp_path / "README.md").write_text("# readme\n", encoding="utf-8")
    (tmp_path / "LICENSE").write_text("license\n", encoding="utf-8")
    source = tmp_path / "src" / "my_plugin"
    source.mkdir(parents=True)
    (source / "__init__.py").write_text("", encoding="utf-8")
    (source / "plugin.py").write_text("", encoding="utf-8")
    return ProjectContext(
        root=tmp_path,
        name="my-plugin",
        source_root=source,
        project_settings={
            "name": "my-plugin",
            "keywords": ["qgis", "test"],
            "version": "0.1.0",
            "description": "A test plugin",
            "readme": "README.md",
            "license": {"file": "LICENSE"},
            "authors": [{"name": "Alice", "email": "alice@example.com"}],
        },
        qgsmith_settings={
            "display-name": "my-plugin",
            "description": "A test plugin",
            "about": "Details",
            "requires-qgis": ">=3.40,<5",
            "category": "Web",
        },
    )


def test_install_into_target_copies_files_and_writes_metadata(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path / "src")
    target = tmp_path / "out"

    plugin_path = PluginInstaller(project).install(
        InstallOptions(output=target)
    )

    assert plugin_path == target / "my-plugin"
    assert (plugin_path / "__init__.py").is_file()
    assert (plugin_path / "plugin.py").is_file()
    assert (plugin_path / "metadata.txt").is_file()
    assert (plugin_path / "README.md").is_file()
    assert (plugin_path / "LICENSE").is_file()
    metadata = (plugin_path / "metadata.txt").read_text(encoding="utf-8")
    assert "name=my-plugin" in metadata
    assert "version=0.1.0" in metadata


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


def test_install_into_profile_uses_python_plugins_subdirectory(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path / "src")
    profiles_root = tmp_path / "QGIS4"
    profile_dir = profiles_root / "profiles" / "default"
    plugins_dir = profile_dir / "python" / "plugins"
    plugins_dir.mkdir(parents=True)
    target = QgisTarget(
        distribution="vanilla",
        command=_environment().command,
        profile="default",
        profiles_root=profiles_root,
        profile_dir=profile_dir,
        plugins_dir=plugins_dir,
    )
    ConfigurationCache(project.root).write(
        Configuration(targets={"vanilla": target}, active="vanilla")
    )

    plugin_path = PluginInstaller(project).install(InstallOptions())

    assert plugin_path == plugins_dir / "my-plugin"


def test_install_refuses_existing_without_force(tmp_path: Path) -> None:
    project = _project(tmp_path / "src")
    target = tmp_path / "out"
    target.mkdir()
    (target / "my-plugin").mkdir()

    with pytest.raises(InstallError, match="already exists"):
        PluginInstaller(project).install(InstallOptions(output=target))


def test_install_force_preserves_foreign_directory(tmp_path: Path) -> None:
    project = _project(tmp_path / "src")
    target = tmp_path / "out"
    (target / "my-plugin").mkdir(parents=True)
    (target / "my-plugin" / "stale.txt").write_text("stale", encoding="utf-8")

    with pytest.raises(InstallError, match="Unmanaged installation"):
        PluginInstaller(project).install(
            InstallOptions(output=target, force=True)
        )

    assert (target / "my-plugin" / "stale.txt").read_text() == "stale"
    assert not (target / "my-plugin" / "__init__.py").exists()


@pytest.mark.parametrize("editable", [False, True])
@pytest.mark.parametrize("change", ["added", "modified"])
def test_force_preserves_local_installation_changes(
    tmp_path, editable, change
):
    project = _project(tmp_path / "src")
    installer = PluginInstaller(project)
    target = tmp_path / "out"
    installed = installer.install(
        InstallOptions(output=target, editable=editable)
    )
    changed = installed / (
        "local.txt" if change == "added" else "metadata.txt"
    )
    changed.write_bytes(b"local edits")
    with pytest.raises(InstallError, match="Unmanaged installation changes"):
        installer.install(
            InstallOptions(output=target, force=True, editable=editable)
        )
    assert changed.read_bytes() == b"local edits"


def test_force_reinstalls_managed_regular_copy(tmp_path):
    project = _project(tmp_path / "src")
    installer = PluginInstaller(project)
    target = tmp_path / "out"
    installed = installer.install(InstallOptions(output=target))
    (project.source_root / "__init__.py").write_bytes(b"# updated\n")
    installer.install(InstallOptions(output=target, force=True))
    assert (installed / "__init__.py").read_bytes() == b"# updated\n"


def test_force_rechecks_files_added_while_staging(tmp_path, monkeypatch):
    project = _project(tmp_path / "src")
    installer = PluginInstaller(project)
    options = InstallOptions(output=tmp_path / "out", force=True)
    installed = installer.install(options)
    original = installer._record_installation

    def stage(staged, destination):
        original(staged, destination)
        (installed / "late.txt").write_bytes(b"new user data")

    monkeypatch.setattr(installer, "_record_installation", stage)
    with pytest.raises(InstallError, match="Unmanaged installation changes"):
        installer.install(options)
    assert (installed / "late.txt").read_bytes() == b"new user data"


def test_install_editable_creates_symlinks(tmp_path: Path) -> None:
    project = _project(tmp_path / "src")
    target = tmp_path / "out"

    try:
        (tmp_path / "probe").symlink_to(project.source_root / "__init__.py")
    except OSError as error:
        pytest.skip(f"File symlinks unavailable: {error}")

    PluginInstaller(project).install(
        InstallOptions(output=target, editable=True)
    )

    plugin_init = target / "my-plugin" / "__init__.py"
    assert plugin_init.is_symlink()
    assert (
        plugin_init.resolve()
        == (project.source_root / "__init__.py").resolve()
    )

    source = project.source_root / "__init__.py"
    source.write_bytes(b"updated")
    assert plugin_init.read_bytes() == b"updated"
    PluginInstaller(project).install(
        InstallOptions(output=target, editable=True, force=True)
    )
    assert plugin_init.is_symlink()
    assert source.read_bytes() == b"updated"


@pytest.mark.parametrize("fail_at", [1, 2])
def test_link_failure_preserves_installation(tmp_path, monkeypatch, fail_at):
    project = _project(tmp_path / "src")
    target = tmp_path / "out"
    existing = PluginInstaller(project).install(InstallOptions(output=target))
    before = (existing / "__init__.py").read_bytes()
    attempts = []

    def link(path, source):
        attempts.append(path)
        if len(attempts) == fail_at:
            raise PermissionError("denied")
        path.touch()

    monkeypatch.setattr(Path, "symlink_to", link)
    options = InstallOptions(output=target, editable=True, force=True)
    with pytest.raises(InstallError, match="symlink.*--editable"):
        PluginInstaller(project).install(options)
    assert len(attempts) == fail_at
    assert list(target.iterdir()) == [existing]
    assert (existing / "__init__.py").read_bytes() == before


@pytest.mark.parametrize("editable", [False, True])
def test_uninstall_removes_plugin_directory(
    tmp_path: Path, editable: bool
) -> None:
    project = _project(tmp_path / "src")
    target = tmp_path / "out"
    source = project.source_root / "__init__.py"
    if editable:
        try:
            (tmp_path / "probe").symlink_to(source)
        except OSError as error:
            pytest.skip(f"File symlinks unavailable: {error}")
    path = PluginInstaller(project).install(
        InstallOptions(output=target, editable=editable)
    )
    if editable:
        source.write_text("# edited since installation\n")
    cache = path / "__pycache__"
    cache.mkdir()
    (cache / "__init__.cpython-312.pyc").write_bytes(b"bytecode")

    removed = PluginInstaller(project).uninstall(
        InstallOptions(output=target), confirm=lambda path: True
    )

    assert removed == target / "my-plugin"
    assert not (target / "my-plugin").exists()
    assert source.is_file()


def test_uninstall_preserves_data_added_to_a_managed_installation(tmp_path):
    project = _project(tmp_path / "src")
    options = InstallOptions(output=tmp_path / "out")
    installer = PluginInstaller(project)
    path = installer.install(options)
    extra = path / "user-data"
    extra.mkdir()
    (extra / "settings.ini").write_bytes(b"local settings")
    with pytest.raises(InstallError, match="Unmanaged installation changes"):
        installer.uninstall(options, confirm=lambda path: True)
    assert (extra / "settings.ini").read_bytes() == b"local settings"


def test_uninstall_missing_raises(tmp_path: Path) -> None:
    project = _project(tmp_path / "src")

    with pytest.raises(InstallError, match="not installed"):
        PluginInstaller(project).uninstall(
            InstallOptions(output=tmp_path / "out"), confirm=lambda path: True
        )


def test_uninstall_without_approval_preserves_installation(tmp_path):
    project = _project(tmp_path / "project")
    options = InstallOptions(output=tmp_path / "installed")
    installer = PluginInstaller(project)
    plugin = installer.install(options)
    original = (plugin / "metadata.txt").read_bytes()
    with pytest.raises(InstallError, match="requires confirmation"):
        installer.uninstall(options)

    def decline(path):
        assert path == plugin
        return False

    with pytest.raises(InstallError, match="cancelled"):
        installer.uninstall(options, confirm=decline)
    assert (plugin / "metadata.txt").read_bytes() == original


def test_uninstall_refuses_a_replacement_after_confirmation(tmp_path):
    project = _project(tmp_path / "project")
    options = InstallOptions(output=tmp_path / "installed")
    installer = PluginInstaller(project)
    plugin = installer.install(options)

    def replace(path):
        path.rename(path.with_name("previous"))
        path.mkdir()
        (path / "user.txt").write_bytes(b"not the approved installation")
        return True

    with pytest.raises(InstallError, match="changed during confirmation"):
        installer.uninstall(options, confirm=replace)
    assert (
        plugin / "user.txt"
    ).read_bytes() == b"not the approved installation"
    assert (plugin.with_name("previous") / "metadata.txt").is_file()


def test_install_without_configuration_raises(tmp_path: Path) -> None:
    project = _project(tmp_path / "src")

    with pytest.raises(InstallError, match="project setup"):
        PluginInstaller(project).install(InstallOptions())
