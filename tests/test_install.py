from pathlib import Path

import pytest

from qgsmith.features.config.configuration import (
    Configuration,
    ConfigurationCache,
    QgisTarget,
)
from qgsmith.features.install.installer import (
    InstallError,
    InstallOptions,
    PluginInstaller,
)
from qgsmith.features.install.profiles import (
    ProfileError,
    ProfileResolver,
    QgisDistribution,
)
from qgsmith.features.qgis.models import (
    QgisCommand,
    QgisEnvironment,
)
from qgsmith.project.context import ProjectContext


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


def _resolver(profile_path: Path) -> ProfileResolver:
    class _Resolver(ProfileResolver):
        def resolve(
            self,
            distribution,
            profile=None,
            *,
            isatty=False,
        ) -> Path:
            return profile_path

    return _Resolver()


def test_install_into_target_copies_files_and_writes_metadata(
    tmp_path: Path,
) -> None:
    project = _project(tmp_path / "src")
    target = tmp_path / "out"

    plugin_path = PluginInstaller(project).install(
        InstallOptions(output=target, interactive=False)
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
    profile_dir = tmp_path / "profile"
    plugins_dir = profile_dir / "python" / "plugins"
    plugins_dir.mkdir(parents=True)
    target = QgisTarget(
        distribution="vanilla",
        environment=_environment(),
        profile="default",
        profiles_root=profile_dir.parent,
        profile_dir=profile_dir,
        plugins_dir=plugins_dir,
    )
    ConfigurationCache(project.root).write(
        Configuration(targets={"vanilla": target}, active="vanilla")
    )

    plugin_path = PluginInstaller(project).install(
        InstallOptions(interactive=False)
    )

    assert plugin_path == plugins_dir / "my-plugin"


def test_install_refuses_existing_without_force(tmp_path: Path) -> None:
    project = _project(tmp_path / "src")
    target = tmp_path / "out"
    target.mkdir()
    (target / "my-plugin").mkdir()

    with pytest.raises(InstallError, match="already exists"):
        PluginInstaller(project).install(
            InstallOptions(output=target, interactive=False)
        )


def test_install_force_overwrites_existing(tmp_path: Path) -> None:
    project = _project(tmp_path / "src")
    target = tmp_path / "out"
    (target / "my-plugin").mkdir(parents=True)
    (target / "my-plugin" / "stale.txt").write_text("stale", encoding="utf-8")

    PluginInstaller(project).install(
        InstallOptions(output=target, force=True, interactive=False)
    )

    assert not (target / "my-plugin" / "stale.txt").exists()
    assert (target / "my-plugin" / "__init__.py").is_file()


def test_install_editable_creates_symlinks(tmp_path: Path) -> None:
    project = _project(tmp_path / "src")
    target = tmp_path / "out"

    try:
        (tmp_path / "probe").symlink_to(project.source_root / "__init__.py")
    except OSError as error:
        pytest.skip(f"File symlinks unavailable: {error}")

    PluginInstaller(project).install(
        InstallOptions(output=target, editable=True, interactive=False)
    )

    plugin_init = target / "my-plugin" / "__init__.py"
    assert plugin_init.is_symlink()
    assert plugin_init.resolve() == (
        project.source_root / "__init__.py"
    ).resolve()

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
    existing = target / project.name
    existing.mkdir(parents=True)
    (existing / "old.py").write_bytes(b"old")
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
    assert (existing / "old.py").read_bytes() == b"old"


def test_uninstall_removes_plugin_directory(tmp_path: Path) -> None:
    project = _project(tmp_path / "src")
    target = tmp_path / "out"
    PluginInstaller(project).install(
        InstallOptions(output=target, interactive=False)
    )

    removed = PluginInstaller(project).uninstall(
        InstallOptions(output=target, interactive=False)
    )

    assert removed == target / "my-plugin"
    assert not (target / "my-plugin").exists()


def test_uninstall_missing_raises(tmp_path: Path) -> None:
    project = _project(tmp_path / "src")

    with pytest.raises(InstallError, match="not installed"):
        PluginInstaller(project).uninstall(
            InstallOptions(output=tmp_path / "out", interactive=False)
        )

def _resolver_for(tmp_path: Path) -> ProfileResolver:
    return ProfileResolver(
        system="Linux",
        home=tmp_path,
        appdata=tmp_path,
    )

def test_profile_resolver_uses_default_when_multiple_profiles(
    tmp_path: Path,
) -> None:
    profiles = tmp_path / "QGIS" / "QGIS4" / "profiles"
    (profiles / "alpha").mkdir(parents=True)
    (profiles / "beta").mkdir()
    (profiles / "profiles.ini").write_text(
        "[core]\ndefaultProfile=beta\n", encoding="utf-8"
    )

    resolved = _resolver_for(tmp_path).resolve(
        QgisDistribution.VANILLA, profile="alpha", isatty=False
    )

    assert resolved == profiles / "alpha"


def test_profile_resolver_rejects_unknown_profile(tmp_path: Path) -> None:
    profiles = tmp_path / "QGIS" / "QGIS4" / "profiles"
    (profiles / "alpha").mkdir(parents=True)
    (profiles / "profiles.ini").write_text(
        "[core]\ndefaultProfile=alpha\n", encoding="utf-8"
    )

    with pytest.raises(ProfileError, match="not found"):
        _resolver_for(tmp_path).resolve(
            QgisDistribution.VANILLA, profile="missing", isatty=False
        )


def test_profile_resolver_requires_explicit_choice_without_tty(
    tmp_path: Path,
) -> None:
    profiles = tmp_path / "QGIS" / "QGIS4" / "profiles"
    (profiles / "alpha").mkdir(parents=True)
    (profiles / "beta").mkdir()
    (profiles / "profiles.ini").write_text(
        "[core]\ndefaultProfile=beta\n", encoding="utf-8"
    )

    with pytest.raises(ProfileError, match="--profile"):
        _resolver_for(tmp_path).resolve(
            QgisDistribution.VANILLA, isatty=False
        )


def test_profile_resolver_single_profile_needs_no_choice(
    tmp_path: Path,
) -> None:
    profiles = tmp_path / "QGIS" / "QGIS4" / "profiles"
    (profiles / "only").mkdir(parents=True)

    resolved = _resolver_for(tmp_path).resolve(
        QgisDistribution.VANILLA, isatty=False
    )

    assert resolved == profiles / "only"

def test_install_without_configuration_raises(tmp_path: Path) -> None:
    project = _project(tmp_path / "src")

    with pytest.raises(InstallError, match="init"):
        PluginInstaller(project).install(
            InstallOptions(interactive=False)
        )
