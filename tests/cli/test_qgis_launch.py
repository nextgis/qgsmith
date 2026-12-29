# SPDX-License-Identifier: GPL-2.0-or-later

import json
import os
import sys
from pathlib import Path
from subprocess import DEVNULL, CompletedProcess
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.features.profile.probe import QgisProfileProbe, QgisProfiles
from qgsmith.features.profile.resolver import ProfileCatalog
from qgsmith.features.project.configuration import ConfigurationCache
from qgsmith.features.qgis.discovery.providers import FlatpakProvider
from qgsmith.features.qgis.launch import QgisLauncher
from qgsmith.features.qgis.models import (
    QgisCommand,
    QgisEnvironment,
    QgisEnvironmentType,
)
from qgsmith.features.qgis.probe import QgisProbe
from qgsmith.features.qgis.service import (
    DiscoveryReport,
    QgisDiscoveryService,
)

runner = CliRunner()


@pytest.fixture
def runtimes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    environments = []
    for folder in ("system QGIS", "other QGIS"):
        prefix = tmp_path / folder
        prefix.mkdir()
        executable = prefix / "qgis"
        executable.touch()
        executable.chmod(0o755)
        environments.append(
            QgisEnvironment(
                QgisCommand(executable),
                prefix,
                prefix / "python" / "plugins",
                "4.4.0-Auckland",
                QgisCommand(Path(sys.executable)),
                "3.14",
                "6.12",
                "test",
                pyqt_version="6.12.2",
            )
        )

    def report():
        return DiscoveryReport((), tuple(environments))

    def probe(command):
        return next(
            runtime for runtime in environments if runtime.command == command
        )

    service = SimpleNamespace(discover_with_report=report, probe_command=probe)
    monkeypatch.setattr(
        QgisDiscoveryService, "for_current_platform", lambda: service
    )
    return environments


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "plugin project"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "maps"\n')
    return root


def test_info_outside_project_reports_unknown_libraries(runtimes):
    result = runner.invoke(app, ["qgis", "info", "system QGIS/qgis", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["schemaVersion"] == 1 and payload["warnings"] == []
    assert payload["data"]["pyqtVersion"] == "6.12.2"
    assert payload["data"]["projVersion"] is None
    assert payload["data"]["prefix"] == str(runtimes[0].prefix)


def test_use_saves_only_installation_and_refuses_ambiguous_version(
    project,
    runtimes,
):
    command = ["--project", str(project), "qgis"]
    selected = runtimes[0].command
    result = runner.invoke(app, [*command, "use", str(selected.executable)])
    assert result.exit_code == 0, result.output
    cache = ConfigurationCache(project)
    config = cache.read()
    assert config.preferred_command == selected and config.targets == {}
    saved = cache.path.read_bytes()

    result = runner.invoke(app, [*command, "use", "4.4.0", "--no-input"])
    assert result.exit_code == 2, result.output
    assert "Ambiguous QGIS" in result.stderr

    result = runner.invoke(app, [*command, "info", "--json"])
    assert json.loads(result.stdout)["data"]["command"] == [
        str(selected.executable)
    ]
    info = runner.invoke(app, ["--project", str(project), "project", "info"])
    assert info.exit_code == 0, info.output
    assert f"Selected QGIS: {selected.executable}" in info.stdout
    assert "Selected profile: Not selected" in info.stdout
    assert cache.path.read_bytes() == saved
    assert not (project / ".qgsmith/profiles").exists()


def test_use_requires_project_before_probing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        QgisDiscoveryService, "for_current_platform", pytest.fail
    )
    result = runner.invoke(
        app, ["--project", str(tmp_path), "qgis", "use", "4.4"]
    )
    assert result.exit_code == 2
    assert "--project" in result.stderr


def test_flatpak_selectors_round_trip_from_list_to_info_and_use(
    project, tmp_path, monkeypatch
):
    flatpak = tmp_path / "flatpak"
    flatpak.touch(mode=0o755)
    app_id = "com.nextgis.ngqgis.ltr"
    ref = f"{app_id}/x86_64/stable"
    installations = ["user", "system"]
    provider = FlatpakProvider(
        which=lambda _: str(flatpak),
        run=lambda args, **_: CompletedProcess(
            args,
            0,
            "".join(f"{ref}\t{scope}\n" for scope in installations),
            "",
        ),
    )
    probes = []

    def probe(args, **_):
        probes.append(args)
        assert "--command=python3" in args and app_id in args
        return CompletedProcess(
            args,
            0,
            json.dumps(
                dict(
                    prefix="/app",
                    standard_plugins_path="/app/plugins",
                    version="3.40",
                    python_version="3.13",
                    python_major=3,
                    python_minor=13,
                    qt_version="6.8",
                )
            ),
            "",
        )

    monkeypatch.setattr(
        QgisDiscoveryService,
        "for_current_platform",
        lambda: QgisDiscoveryService((provider,), QgisProbe(run=probe)),
    )
    command = ["--project", str(project), "qgis"]
    listing = runner.invoke(app, [*command, "list", "--json"])
    assert listing.exit_code == 0, listing.output
    data = json.loads(listing.stdout)["data"]
    assert {item["selector"] for item in data} == {
        f"user:{ref}",
        f"system:{ref}",
    }
    assert all(item["executable"] == str(flatpak) for item in data)
    assert all("active" not in item for item in data)
    text = runner.invoke(app, [*command, "list", "--color", "never"])
    assert "Active" not in text.stdout
    with (project / "pyproject.toml").open("a") as stream:
        stream.write("\n[tool.qgsmith]\n")
    text = runner.invoke(app, [*command, "list"])
    assert "Active" in text.stdout and text.stdout.count("No") == 2
    assert (
        "Flatpak (system)" in text.stdout and "Flatpak (user)" in text.stdout
    )
    assert "NextGIS QGIS LTR" in text.stdout
    assert not probes and not ConfigurationCache(project).path.exists()

    ambiguous = runner.invoke(app, [*command, "info", app_id, "--no-input"])
    assert ambiguous.exit_code == 2, ambiguous.output
    assert "Ambiguous QGIS" in ambiguous.stderr
    used = runner.invoke(app, [*command, "use", "2"])
    assert f"Selector: user:{ref}" in used.stdout
    installations.remove("system")
    listing = runner.invoke(app, [*command, "list", "--json"])
    (remaining,) = json.loads(listing.stdout)["data"]
    assert remaining["active"] and remaining["selector"] == f"user:{ref}"
    installations.append("system")
    selected = f"system:{ref}"
    probes.clear()
    number = str(
        next(i for i, row in enumerate(data, 1) if row["selector"] == selected)
    )
    used = runner.invoke(app, [*command, "use", number, "--json"])
    assert used.exit_code == 0, used.output
    assert json.loads(used.stdout)["data"]["selector"] == selected
    assert len(probes) == 1 and "--system" in probes[0]
    saved = ConfigurationCache(project).read().preferred_command
    assert saved is not None and saved.flatpak_selector == selected
    probes.clear()
    listing = runner.invoke(app, [*command, "list", "--json"])
    assert {
        row["selector"]: row["active"]
        for row in json.loads(listing.stdout)["data"]
    } == {selected: True, f"user:{ref}": False}
    assert not probes
    info = runner.invoke(app, [*command, "info", "--json"])
    assert info.exit_code == 0, info.output
    assert json.loads(info.stdout)["data"]["selector"] == selected
    assert len(probes) == 1 and "--system" in probes[0]
    probes.clear()
    info = runner.invoke(
        app, ["--project", str(project), "project", "info", "--json"]
    )
    assert info.exit_code == 0, info.output
    report = json.loads(info.stdout)
    assert report["data"]["qgis"]["command"] == saved.to_dict()
    assert report["data"]["profile"] is None
    assert report["warnings"] == []
    assert not probes
    installations.remove("system")
    probes.clear()
    text = runner.invoke(app, [*command, "list"])
    assert "Flatpak (user)" not in text.stdout and "Yes" not in text.stdout
    assert runner.invoke(app, [*command, "use", "2"]).exit_code == 2
    missing = runner.invoke(app, [*command, "info", "--no-input"])
    assert missing.exit_code == 1, missing.output
    assert f"QGIS Flatpak installation not found: {selected}" in missing.stderr
    assert not probes


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX execute permission")
def test_use_rejects_non_executable_launcher_with_working_python(
    project, runtimes
):
    executable = runtimes[0].command.executable
    executable.chmod(0o644)
    result = runner.invoke(
        app, ["--project", str(project), "qgis", "use", str(executable)]
    )
    assert result.exit_code == 1, result.output
    assert "launcher is not executable" in result.stderr
    assert not ConfigurationCache(project).path.exists()


@pytest.mark.parametrize("wait", [False, True])
def test_run_uses_project_profile_and_invocation_relative_map(
    monkeypatch,
    tmp_path,
    project,
    runtimes,
    wait,
):
    runtime = runtimes[0]
    profile = project / ".qgsmith" / "profiles" / "test profile"
    profile.mkdir(parents=True)
    map_file = tmp_path / "my map.qgz"
    map_file.touch()
    calls = []
    waited = []

    def popen(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(pid=4321, wait=lambda: waited.append(True) or 0)

    monkeypatch.setattr("qgsmith.features.qgis.launch.subprocess.Popen", popen)
    result = runner.invoke(
        app,
        [
            "--project",
            str(project),
            "qgis",
            "run",
            map_file.name,
            "--qgis",
            str(runtime.command.executable),
            "--isolated",
            "-p",
            profile.name,
            "--no-plugins",
            "--no-splash",
            "--json",
            *(["--wait"] if wait else []),
            "--",
            "--noversioncheck",
            "with spaces",
        ],
    )

    assert result.exit_code == 0, result.output
    command, kwargs = calls[0]
    assert command == (
        str(runtime.command.executable),
        "--profiles-path",
        str(profile.parent.parent),
        "--profile",
        profile.name,
        "--noplugins",
        "--nologo",
        "--project",
        str(map_file),
        "--noversioncheck",
        "with spaces",
    )
    assert kwargs["cwd"] == tmp_path
    assert kwargs["env"]["QGIS_CUSTOM_CONFIG_PATH"] == str(
        profile.parent.parent
    )
    assert bool(waited) is wait
    assert kwargs.get("stdin") == (None if wait else DEVNULL)
    assert json.loads(result.stdout)["data"]["pid"] == 4321


def test_run_requires_type_for_ambiguous_profile(
    monkeypatch,
    tmp_path,
    project,
    runtimes,
):
    root = tmp_path / "profiles"
    (root / "dev").mkdir(parents=True)
    (project / ".qgsmith/profiles/dev").mkdir(parents=True)
    monkeypatch.setattr(
        QgisProfileProbe,
        "probe",
        lambda self, env: QgisProfiles(root, ProfileCatalog(root).list()),
    )
    result = runner.invoke(
        app,
        [
            "--project",
            str(project),
            "qgis",
            "run",
            "--qgis",
            str(runtimes[0].command.executable),
            "--profile",
            "dev",
        ],
    )

    assert result.exit_code == 2
    assert "specify --user or --isolated" in result.stderr


@pytest.mark.parametrize("action", ["python", "shell"])
def test_foreground_child_preserves_environment_and_returns_status(
    monkeypatch,
    tmp_path,
    runtimes,
    action,
):
    if sys.platform == "win32":
        monkeypatch.setenv("COMSPEC", str(tmp_path / "shell.exe"))
    else:
        monkeypatch.setenv("SHELL", str(tmp_path / "shell"))
    monkeypatch.setenv("QGIS_PREFIX_PATH", "original")
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return CompletedProcess(command, 7)

    monkeypatch.setattr("qgsmith.features.qgis.launch.subprocess.run", run)
    runtime = runtimes[0]
    arguments = ["-m", "pytest", "-v", "--", "test file"]
    result = runner.invoke(
        app,
        [
            "qgis",
            action,
            "--qgis",
            str(runtime.command.executable),
            *(["--", *arguments] if action == "python" else []),
        ],
    )

    assert result.exit_code == 7, result.output
    command, kwargs = calls[0]
    if action == "python":
        assert command == runtime.python_command.invocation(*arguments)
    else:
        expected = os.environ[
            "COMSPEC" if sys.platform == "win32" else "SHELL"
        ]
        assert command == (expected,)
    assert kwargs["cwd"] == tmp_path
    assert kwargs["env"]["QGIS_PREFIX_PATH"] == str(runtime.prefix)
    assert os.environ["QGIS_PREFIX_PATH"] == "original"
    assert result.stdout == ""


def test_python_rejects_child_options_without_separator():
    result = runner.invoke(app, ["qgis", "python", "-c", "print(1)"])
    assert result.exit_code == 2
    assert "[-- ARGS...]" in result.stderr


@pytest.mark.parametrize("action", ["desktop", "python", "shell"])
def test_flatpak_scopes_filesystem_grants(tmp_path, monkeypatch, action):
    cwd = tmp_path / "work directory"
    cwd.mkdir()
    profile = tmp_path / "config" / "profiles" / "one profile"
    profile.mkdir(parents=True)
    project = tmp_path / "maps" / "a map.qgz"
    project.parent.mkdir()
    project.touch()
    flatpak = tmp_path / "flatpak"
    app_id = "org.qgis.qgis"
    runtime = QgisEnvironment(
        QgisCommand(flatpak, ("run", app_id)),
        Path("/app"),
        Path("/app/plugins"),
        "4.4.0",
        QgisCommand(flatpak, ("run", "--command=python3", app_id)),
        "3.14",
        "6.12",
        "test",
        QgisEnvironmentType.FLATPAK,
    )
    calls = []

    def launch(command, **kwargs):
        calls.append(command)
        return CompletedProcess(command, 0)

    monkeypatch.setattr(
        "qgsmith.features.qgis.launch.subprocess.Popen", launch
    )
    monkeypatch.setattr("qgsmith.features.qgis.launch.subprocess.run", launch)
    launcher = QgisLauncher(runtime, cwd)
    if action == "desktop":
        launcher.start_desktop(profile, project=project)
    elif action == "python":
        launcher.run_python(("-c", "pass"))
    else:
        launcher.run_shell()

    command = calls[0]
    flatpak_options = command[2 : command.index(app_id)]
    assert f"--cwd={cwd}" in flatpak_options
    grants = {
        arg for arg in flatpak_options if arg.startswith("--filesystem=")
    }
    expected = {f"--filesystem={cwd}:ro"}
    if action == "desktop":
        expected.update(
            {f"--filesystem={profile}", f"--filesystem={project}:ro"}
        )
        assert command[-2:] == ("--project", str(project))
    else:
        child = "python3" if action == "python" else "sh"
        assert f"--command={child}" in flatpak_options
    assert grants == expected
