import platform
import subprocess
import sys
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from qgsmith.features.qgis.discovery.providers import (
    FixedPathProvider,
    FlatpakProvider,
    GlobPathProvider,
    PathProvider,
    QgisDiscoveryProvider,
    QgisDiscoveryProviderFactory,
    WindowsRegistryProvider,
)
from qgsmith.features.qgis.models import (
    QgisCandidate,
    QgisCommand,
    QgisEnvironment,
    QgisEnvironmentType,
)
from qgsmith.features.qgis.probe import (
    _PROBE_SCRIPT,
    QgisProbe,
    QgisProbeError,
)
from qgsmith.features.qgis.service import QgisDiscoveryService


def test_path_provider_uses_which() -> None:
    provider = PathProvider(which=lambda executable: "/tools/qgis")

    candidates = tuple(provider.discover())

    assert candidates == (
        QgisCandidate(QgisCommand(Path("/tools/qgis")), "PATH"),
    )


def test_path_provider_uses_qgis_process() -> None:
    provider = PathProvider(
        which=lambda executable: "/tools/qgis_process",
        executable="qgis_process",
    )

    assert tuple(provider.discover()) == (
        QgisCandidate(QgisCommand(Path("/tools/qgis_process")), "PATH"),
    )


def test_glob_provider_is_bounded_to_given_root(tmp_path: Path) -> None:
    executable = tmp_path / "QGIS 3.40" / "bin" / "qgis"
    executable.parent.mkdir(parents=True)
    executable.touch()
    provider = GlobPathProvider(tmp_path, "*/bin/qgis", "/opt")

    assert tuple(provider.discover()) == (
        QgisCandidate(QgisCommand(executable), "/opt"),
    )


def test_fixed_provider_classifies_nextgis_environment(tmp_path: Path) -> None:
    executable = tmp_path / "ngqgis.exe"
    executable.touch()
    provider = FixedPathProvider(
        (executable,), "C:\\NextGIS", QgisEnvironmentType.NEXTGIS
    )

    assert tuple(provider.discover()) == (
        QgisCandidate(
            QgisCommand(executable), "C:\\NextGIS", QgisEnvironmentType.NEXTGIS
        ),
    )


def test_flatpak_provider_creates_sandbox_command() -> None:
    def run(*args: object, **kwargs: object) -> CompletedProcess[str]:
        return CompletedProcess(["flatpak"], 0, "org.qgis.qgis\n", "")

    provider = FlatpakProvider(
        which=lambda executable: "/usr/bin/flatpak", run=run
    )

    candidates = tuple(provider.discover())

    assert candidates == (
        QgisCandidate(
            QgisCommand(Path("/usr/bin/flatpak"), ("run", "org.qgis.qgis")),
            "Flatpak",
            QgisEnvironmentType.FLATPAK,
        ),
    )


def test_flatpak_provider_uses_ngqgis_for_nextgis_qgis() -> None:
    def run(*args: object, **kwargs: object) -> CompletedProcess[str]:
        return CompletedProcess(["flatpak"], 0, "com.nextgis.ngqgis\n", "")

    provider = FlatpakProvider(
        which=lambda executable: "/usr/bin/flatpak", run=run
    )

    assert tuple(provider.discover()) == (
        QgisCandidate(
            QgisCommand(
                Path("/usr/bin/flatpak"),
                ("run", "--command=ngqgis", "com.nextgis.ngqgis"),
            ),
            "Flatpak",
            QgisEnvironmentType.NEXTGIS_FLATPAK,
        ),
    )


def test_flatpak_provider_keeps_nextgis_channel_launchers() -> None:
    provider = FlatpakProvider(
        which=lambda _: "/usr/bin/flatpak",
        run=lambda *_args, **_kwargs: CompletedProcess(
            [], 0, "com.nextgis.ngqgis.ltr\ncom.nextgis.ngqgis.edge\n", ""
        ),
    )

    assert {
        candidate.command.arguments for candidate in provider.discover()
    } == {
        ("run", "com.nextgis.ngqgis.ltr"),
        ("run", "com.nextgis.ngqgis.edge"),
    }


def test_linux_factory_does_not_probe_appimages() -> None:
    providers = QgisDiscoveryProviderFactory.for_linux(Path("/home/tester"))

    assert not any(
        isinstance(provider, GlobPathProvider)
        and provider._source == "AppImage"
        for provider in providers
    )


def test_windows_factory_includes_qgis_bin_launchers() -> None:
    providers = QgisDiscoveryProviderFactory.for_windows(
        {"ProgramFiles": r"C:\Program Files"}
    )
    fixed_paths = {
        path
        for provider in providers
        if isinstance(provider, FixedPathProvider)
        and provider._source in {"OSGeo4W", "standalone"}
        for path in provider._paths
    }

    assert {
        provider._executable
        for provider in providers
        if isinstance(provider, PathProvider)
    } >= {"qgis-bin.exe", "qgis-ltr-bin.exe"}
    assert {
        provider._pattern
        for provider in providers
        if isinstance(provider, GlobPathProvider)
    } >= {"QGIS */bin/qgis-bin.exe", "QGIS */bin/qgis-ltr-bin.exe"}
    assert {
        Path(r"C:\OSGeo4W\bin\qgis-bin.exe"),
        Path(r"C:\OSGeo4W\bin\qgis-ltr-bin.exe"),
        Path(r"C:\QGIS\bin\qgis-bin.exe"),
        Path(r"C:\QGIS\bin\qgis-ltr-bin.exe"),
    } <= fixed_paths


def test_registry_provider_includes_qgis_bin_launchers(tmp_path: Path) -> None:
    executable_directory = tmp_path / "bin"
    executable_directory.mkdir()
    qgis_bin = executable_directory / "qgis-bin.exe"
    qgis_ltr_bin = executable_directory / "qgis-ltr-bin.exe"
    qgis_bin.touch()
    qgis_ltr_bin.touch()

    class RegistryKey:
        def __enter__(self) -> "RegistryKey":
            return self

        def __exit__(self, *args: object) -> None:
            return None

    class Registry:
        @staticmethod
        def OpenKey(root_key: object, subkey_name: str) -> RegistryKey:
            return RegistryKey()

        @staticmethod
        def QueryValueEx(
            subkey: RegistryKey, value_name: str
        ) -> tuple[str, object]:
            return str(tmp_path), object()

    candidates = WindowsRegistryProvider._candidates_from_subkey(
        Registry, object(), "QGIS"
    )

    assert {candidate.command.executable for candidate in candidates} == {
        qgis_bin,
        qgis_ltr_bin,
    }


def test_parse_probe_output_ignores_other_qgis_output() -> None:
    result = QgisProbe.parse_output(
        "QGIS starting\n"
        '{"prefix":"/opt/qgis","standard_plugins_path":"/opt/qgis/python/plugins",'
        '"version":"3.40.0","python_version":"3.12.1",'
        '"python_major":3,"python_minor":12,"qt_version":"5.15.16"}\n'
    )

    assert result.prefix == Path("/opt/qgis")
    assert result.standard_plugins_path == Path("/opt/qgis/python/plugins")
    assert result.python_minor == 12


_SUFFIX = ".exe" if platform.system() == "Windows" else ""


def test_probe_uses_python_without_starting_qgis(tmp_path: Path) -> None:
    qgis = tmp_path / "bin" / "qgis"
    qgis.parent.mkdir()
    qgis.touch()

    python = qgis.parent / f"python3.12{_SUFFIX}"

    python.touch()
    captured: list[tuple[str, ...]] = []

    def run(command, **kwargs):
        captured.append(command)
        return CompletedProcess(
            command,
            0,
            '{"prefix":"/qgis","standard_plugins_path":"/qgis/plugins",'
            '"version":"3.40","python_version":"3.12.1",'
            '"python_major":3,"python_minor":12,"qt_version":"5.15"}\n',
            "",
        )

    environment = QgisProbe(run=run).probe(
        QgisCandidate(QgisCommand(qgis), "PATH")
    )

    assert captured
    assert captured[0][0] == str(python)
    assert captured[0][1:] == ("-s", "-B", "-c", _PROBE_SCRIPT)
    assert environment.python_command == QgisCommand(python)
    assert environment.version == "3.40"


def test_probe_isolates_imports_and_bytecode(tmp_path, monkeypatch):
    project = tmp_path / "project"
    user_modules = tmp_path / "user modules"
    install = tmp_path / "install"
    qgis = install / "bin" / "qgis"
    bindings = install / "python"
    for path in (project, user_modules, qgis.parent, bindings):
        path.mkdir(parents=True)
    monkeypatch.chdir(project)
    monkeypatch.setenv("PYTHONPATH", str(user_modules))
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    (project / "qgis.py").write_text("raise RuntimeError('project import')")
    (user_modules / "qgis.py").write_text("raise RuntimeError('user import')")
    (bindings / "qgis.py").write_text("VERSION = '4.4.0'")
    monkeypatch.setattr(
        QgisProbe,
        "resolve_python_candidates",
        lambda *_args: (Path(sys.executable),),
    )
    directories = []

    def run(command, **kwargs):
        directories.append(Path(kwargs["cwd"]))
        assert directories[0] != project and directories[0].is_dir()
        assert kwargs["env"]["PYTHONPATH"] == str(bindings)
        script = (
            "import qgis; assert qgis.VERSION == '4.4.0'; "
            'print(\'{"prefix":"/install","standard_plugins_path":"/p",\''
            '\'"version":"4.4.0","python_version":"3.12",\''
            '\'"python_major":3,"python_minor":12,"qt_version":"6"}\')'
        )
        return subprocess.run((*command[:-1], script), **kwargs)

    environment = QgisProbe(run=run).probe(
        QgisCandidate(QgisCommand(qgis), "test")
    )

    assert environment.version == "4.4.0"
    assert not list(tmp_path.rglob("__pycache__"))
    assert not directories[0].exists()


def test_probe_rejects_qgis_process_without_starting_subprocess() -> None:
    def run(*args: object, **kwargs: object) -> CompletedProcess[str]:
        raise AssertionError("qgis_process must not receive the GUI probe")

    candidate = QgisCandidate(QgisCommand(Path("/tools/qgis_process")), "PATH")

    with pytest.raises(QgisProbeError, match="cannot execute"):
        QgisProbe(run=run).probe(candidate)


def test_probe_rejects_nextgis_process_without_starting_subprocess() -> None:
    def run(*args: object, **kwargs: object) -> CompletedProcess[str]:
        raise AssertionError("ngqgis_process must not receive the GUI probe")

    candidate = QgisCandidate(
        QgisCommand(Path("/tools/ngqgis_process.exe")), "NextGIS"
    )

    with pytest.raises(QgisProbeError, match="cannot execute"):
        QgisProbe(run=run).probe(candidate)


def test_resolve_python_follows_devtools_windows_order(tmp_path: Path) -> None:
    qgis_executable = tmp_path / "conda" / "Library" / "bin" / "qgis.exe"
    qgis_executable.parent.mkdir(parents=True)
    qgis_executable.touch()
    local_python = qgis_executable.parent / "python3.12.exe"
    local_python.touch()
    conda_python = qgis_executable.parent.parent.parent / "python3.exe"
    conda_python.touch()

    assert (
        QgisProbe.resolve_python_executable(qgis_executable, 3, 12, "Windows")
        == conda_python
    )


def test_resolve_python_uses_windows_standalone_apps_layout(
    tmp_path: Path,
) -> None:
    qgis_executable = tmp_path / "QGIS 3.40" / "bin" / "qgis-bin.exe"
    qgis_executable.parent.mkdir(parents=True)
    qgis_executable.touch()
    standalone_python = (
        qgis_executable.parent.parent / "apps" / "Python312" / "python.exe"
    )
    standalone_python.parent.mkdir(parents=True)
    standalone_python.touch()

    assert (
        QgisProbe.resolve_python_executable(qgis_executable, 3, 12, "Windows")
        == standalone_python
    )


def test_resolve_python_prefers_matching_windows_standalone_version(
    tmp_path: Path,
) -> None:
    qgis_executable = tmp_path / "QGIS 3.40" / "bin" / "qgis-bin.exe"
    qgis_executable.parent.mkdir(parents=True)
    qgis_executable.touch()
    for version in ("Python310", "Python312"):
        python = (
            qgis_executable.parent.parent / "apps" / version / "python.exe"
        )
        python.parent.mkdir(parents=True)
        python.touch()

    assert QgisProbe.resolve_python_executable(
        qgis_executable, 3, 12, "Windows"
    ) == (qgis_executable.parent.parent / "apps" / "Python312" / "python.exe")


def test_flatpak_probe_runs_inline_python_inside_sandbox(
    tmp_path: Path,
) -> None:
    flatpak = tmp_path / "flatpak"
    flatpak.touch()
    captured_command: tuple[str, ...] | None = None

    def run(
        command: tuple[str, ...], **kwargs: object
    ) -> CompletedProcess[str]:
        nonlocal captured_command
        captured_command = command
        return CompletedProcess(
            command,
            0,
            '{"prefix":"/app","standard_plugins_path":"/app/plugins",'
            '"version":"3.40","python_version":"3.12.1",'
            '"python_major":3,"python_minor":12,"qt_version":"5.15"}\n',
            "",
        )

    candidate = QgisCandidate(
        QgisCommand(
            flatpak, ("run", "--command=ngqgis", "com.nextgis.ngqgis")
        ),
        "Flatpak",
        QgisEnvironmentType.NEXTGIS_FLATPAK,
    )

    environment = QgisProbe(run=run).probe(candidate)

    assert captured_command is not None
    assert captured_command[:-1] == (
        str(flatpak),
        "run",
        "--cwd=/",
        "--command=python3",
        "com.nextgis.ngqgis",
        "-s",
        "-B",
        "-c",
    )
    assert "import os" in captured_command[-1]
    assert 'QgsApplication.setPrefixPath("/app", True)' in captured_command[-1]
    assert (
        "application = QgsApplication([], False, profile)"
        in captured_command[-1]
    )
    assert environment.python_command == QgisCommand(
        flatpak,
        ("run", "--command=python3", "com.nextgis.ngqgis"),
    )


def test_resolve_python_uses_macos_brew_bin(tmp_path: Path) -> None:
    qgis_executable = tmp_path / "bin" / "qgis"
    qgis_executable.parent.mkdir()
    qgis_executable.touch()
    brew_python = qgis_executable.parent / "bin" / "python3.12"
    brew_python.parent.mkdir()
    brew_python.touch()

    assert (
        QgisProbe.resolve_python_executable(qgis_executable, 3, 12, "Darwin")
        == brew_python
    )


class _Candidates(QgisDiscoveryProvider):
    def __init__(self, candidates: tuple[QgisCandidate, ...]):
        self._candidates = candidates

    def discover(self) -> tuple[QgisCandidate, ...]:
        return self._candidates


class _Probe:
    def probe(self, candidate: QgisCandidate) -> QgisEnvironment:
        if candidate.source == "broken":
            raise QgisProbeError("broken")
        return QgisEnvironment(
            command=candidate.command,
            prefix=Path("/opt/qgis"),
            standard_plugins_path=Path("/opt/qgis/python/plugins"),
            version="3.40",
            python_command=QgisCommand(Path("/opt/qgis/bin/python3")),
            python_version="3.12",
            qt_version="5.15",
            source=candidate.source,
        )


def test_service_skips_broken_candidates_and_deduplicates() -> None:
    valid = QgisCandidate(QgisCommand(Path("/opt/qgis/bin/qgis")), "known")
    process = QgisCandidate(
        QgisCommand(Path("/opt/qgis/bin/qgis_process")), "known"
    )
    broken = QgisCandidate(QgisCommand(Path("/bad/qgis")), "broken")
    service = QgisDiscoveryService(
        (_Candidates((valid, process, broken, valid)),), _Probe()
    )

    environments = service.discover()

    assert len(environments) == 1
    assert environments[0].command == valid.command
    assert environments[0].process_command == process.command


def test_service_pairs_nextgis_process_and_deduplicates_launchers() -> None:
    first_launcher = QgisCandidate(
        QgisCommand(Path("/opt/nextgis/qgis.exe")), "NextGIS"
    )
    second_launcher = QgisCandidate(
        QgisCommand(Path("/opt/nextgis/qgis-bin.exe")), "NextGIS"
    )
    process = QgisCandidate(
        QgisCommand(Path("/opt/nextgis/ngqgis_process.exe")), "NextGIS"
    )
    service = QgisDiscoveryService(
        (_Candidates((first_launcher, second_launcher, process)),), _Probe()
    )

    environments = service.discover()

    assert len(environments) == 1
    assert environments[0].process_command == process.command
    distinct = service.discover_with_report(distinct_launchers=True)
    assert [item.command for item in distinct.environments] == [
        first_launcher.command,
        second_launcher.command,
    ]


def test_resolve_python_candidates_finds_windows_standalone(
    tmp_path: Path,
) -> None:
    qgis = tmp_path / "QGIS 3.40" / "bin" / "qgis-bin.exe"
    qgis.parent.mkdir(parents=True)
    qgis.touch()
    python = tmp_path / "QGIS 3.40" / "apps" / "Python312" / "python.exe"
    python.parent.mkdir(parents=True)
    python.touch()

    candidates = QgisProbe.resolve_python_candidates(qgis, "Windows")

    assert python in candidates


def test_resolve_python_candidates_finds_osgeo4w(
    tmp_path: Path,
) -> None:
    qgis = tmp_path / "OSGeo4W" / "bin" / "qgis.exe"
    qgis.parent.mkdir(parents=True)
    qgis.touch()
    python = tmp_path / "OSGeo4W" / "apps" / "Python312" / "python.exe"
    python.parent.mkdir(parents=True)
    python.touch()

    candidates = QgisProbe.resolve_python_candidates(qgis, "Windows")

    assert python in candidates


def test_discover_with_report_lists_failures() -> None:
    broken = QgisCandidate(QgisCommand(Path("/bad/qgis")), "broken")
    service = QgisDiscoveryService((_Candidates((broken,)),), _Probe())

    report = service.discover_with_report()

    assert report.environments == ()
    assert len(report.failures) == 1
    assert "broken" in report.failures[0]
