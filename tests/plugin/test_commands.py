# SPDX-License-Identifier: GPL-2.0-or-later

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.features.plugin.session import (
    PluginSession,
    SessionAction,
    SessionOutcomeUnknown,
    SessionProcess,
)
from qgsmith.features.project.configuration import (
    Configuration,
    ConfigurationCache,
    QgisTarget,
)
from qgsmith.features.qgis.models import QgisCommand, QgisEnvironment
from qgsmith.features.qgis.probe import QgisProbeError

runner = CliRunner()


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["project", "create", "maps", "--no-setup"])
    assert result.exit_code == 0, result.output
    root = tmp_path / "QGIS4"
    directory = root / "profiles" / "default"
    plugins = directory / "python" / "plugins"
    plugins.mkdir(parents=True)
    target = QgisTarget(
        "vanilla",
        QgisCommand(tmp_path / "qgis"),
        "default",
        root,
        directory,
        plugins,
    )
    ConfigurationCache(tmp_path / "maps").write(
        Configuration({"vanilla": target}, "vanilla")
    )
    ini = directory / "QGIS" / "QGIS4.ini"
    ini.parent.mkdir()
    ini.write_bytes(
        b"[General]\r\nlocale=ru\r\n[PythonPlugins]\r\n"
        b"other=true\r\n[Elsewhere]\r\nmaps=example\r\n"
    )
    return target, ini


def plugin(*arguments):
    return runner.invoke(app, ["--project", "maps", "plugin", *arguments])


def processes(monkeypatch, *items):
    monkeypatch.setattr(
        "qgsmith.features.plugin.devtools.list_processes", lambda: items
    )


def test_offline_info_install_autoload_and_remove(sandbox, monkeypatch):
    target, ini = sandbox
    original = ini.read_bytes()
    processes(monkeypatch)
    result = plugin("info", "--json")
    assert result.exit_code == 0, result.output
    before = json.loads(result.stdout)["data"]
    assert before["installed"] is False and before["enabled"] is False
    assert before["running"] is False and before["loaded"] is None
    result = plugin("install", "-e")
    assert result.exit_code == 0, result.output
    assert ini.read_bytes() == original

    result = plugin("enable", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"]["enabled"] is True
    enabled = original.replace(b"[Elsewhere]", b"maps=true\r\n[Elsewhere]")
    assert ini.read_bytes() == enabled
    timestamp = ini.stat().st_mtime_ns
    assert plugin("enable").exit_code == 0
    assert ini.stat().st_mtime_ns == timestamp

    result = plugin("info", "--json")
    assert result.exit_code == 0, result.output
    installed = json.loads(result.stdout)["data"]
    assert installed["installed"] is True and installed["enabled"] is True
    assert installed["mode"] == "editable" and installed["version"] == "0.1.0"
    assert installed["path"] == str(target.plugins_dir / "maps")
    assert plugin("disable").exit_code == 0
    assert ini.read_bytes() == enabled.replace(b"maps=true", b"maps=false")
    assert plugin("uninstall", "--yes").exit_code == 0
    assert not (target.plugins_dir / "maps").exists()
    assert (Path(installed["source"]) / "__init__.py").is_file()


def test_now_without_matching_process_and_reload_failure(sandbox, monkeypatch):
    target, ini = sandbox
    processes(
        monkeypatch, SimpleNamespace(pid=21, profile="other", title="QGIS")
    )
    for action, extra in (
        ("install", ("-e",)),
        ("enable", ()),
        ("disable", ()),
        ("uninstall", ("--yes",)),
    ):
        result = plugin(action, "--now", "--json", *extra)
        assert result.exit_code == 0, result.output
        data = json.loads(result.stdout)
        assert data["data"]["session"] == "skipped"
        assert "session action skipped" in data["warnings"][0]
    assert not (target.plugins_dir / "maps").exists()
    assert b"maps=false" in ini.read_bytes()
    for action in ("load", "unload", "reload"):
        result = plugin(action)
        assert result.exit_code == 1 and "No QGIS process" in result.stderr


def test_unsupported_devtools_blocks_now_before_writes(sandbox, monkeypatch):
    target, ini = sandbox
    original = ini.read_bytes()
    processes(monkeypatch, SimpleNamespace(pid=21, profile=None, title="Desk"))
    result = plugin("install", "--now")
    assert result.exit_code == 1, result.output
    assert "no session action was sent" in result.stderr
    assert not (target.plugins_dir / "maps").exists()
    assert not Path("maps/build").exists()
    assert plugin("install").exit_code == 0
    for action, extra in (("enable", ()), ("uninstall", ("--yes",))):
        result = plugin(action, "--now", *extra)
        assert result.exit_code == 1 and "DevTools" in result.stderr
    assert ini.read_bytes() == original
    assert (target.plugins_dir / "maps" / "metadata.txt").is_file()
    result = plugin("info", "--json")
    data = json.loads(result.stdout)["data"]
    assert data["running"] is True and data["loaded"] is None


def test_unknown_discovery_is_not_absence(sandbox, monkeypatch):
    target, _ = sandbox

    def unavailable():
        raise OSError("discovery is unavailable")

    monkeypatch.setattr(
        "qgsmith.features.plugin.devtools.list_processes", unavailable
    )
    result = plugin("install", "--now")
    assert (
        result.exit_code == 1 and "discovery is unavailable" in result.stderr
    )
    assert not (target.plugins_dir / "maps").exists()
    result = plugin("info", "--json")
    assert json.loads(result.stdout)["data"]["running"] is None


def test_unsupported_discovery_host_is_not_absence(sandbox, monkeypatch):
    target, _ = sandbox
    from qgsmith.features.qgis.processes import ProcessError

    def unsupported():
        raise ProcessError("QGIS process discovery requires Linux.")

    monkeypatch.setattr(
        "qgsmith.features.plugin.devtools.list_processes", unsupported
    )
    result = plugin("install", "--now")
    assert result.exit_code == 1 and "requires Linux" in result.stderr
    assert not (target.plugins_dir / "maps").exists()


class TestTransport:
    __test__ = False

    def __init__(self):
        self.actions = []
        self.active = False
        self.lose_reply = False

    def check(self, process, profile):
        assert process.profile == profile

    def loaded(self, process, package):
        return self.active

    def apply(self, process, package, action):
        self.actions.append((process.pid, package, action))
        if self.lose_reply:
            raise SessionOutcomeUnknown("Lost acknowledgement")
        self.active = action != SessionAction.UNLOAD


def test_now_pid_selection_known_completion_and_unknown_outcome(
    sandbox,
    monkeypatch,
):
    target, ini = sandbox
    candidates = (
        SessionProcess(41, "First window", target.profile_dir),
        SessionProcess(42, "Second window", target.profile_dir),
    )
    transport = TestTransport()
    monkeypatch.setattr(
        "qgsmith.cli.commands.plugin.plugin_session",
        lambda path, package: PluginSession(
            path, package, lambda: candidates, transport
        ),
    )
    result = plugin("install", "--now", "--no-input")
    assert result.exit_code == 2, result.output
    assert "First window" in result.stderr and "Second window" in result.stderr
    assert not (target.plugins_dir / "maps").exists()
    result = plugin("install", "--now", "--pid", "42")
    assert result.exit_code == 0, result.output
    assert transport.actions == [(42, "maps", SessionAction.LOAD)]
    result = plugin("install", "--force", "--now", "--pid", "42")
    assert result.exit_code == 0, result.output
    assert transport.actions[-1] == (42, "maps", SessionAction.RELOAD)

    transport.lose_reply = True
    result = plugin("enable", "--now", "--pid", "42", "--json")
    assert result.exit_code == 3, result.output
    assert "Session outcome unknown" in result.stderr
    assert json.loads(result.stdout)["data"]["session"] == "unknown"
    assert b"maps=true" in ini.read_bytes()
    assert transport.actions.count((42, "maps", SessionAction.LOAD)) == 2

    result = plugin("uninstall", "--now", "--yes", "--pid", "42")
    assert result.exit_code == 1 and "Session outcome unknown" in result.stderr
    assert (target.plugins_dir / "maps").is_dir()
    assert transport.actions.count((42, "maps", SessionAction.UNLOAD)) == 1
    transport.lose_reply = False
    result = plugin("uninstall", "--now", "--yes", "--pid", "42")
    assert result.exit_code == 0, result.output
    assert not (target.plugins_dir / "maps").exists()


def test_profile_scope_is_explicit_when_names_collide(sandbox):
    target, user_ini = sandbox
    isolated = Path("maps/.qgsmith/profiles/default/QGIS/QGIS4.ini")
    isolated.parent.mkdir(parents=True)
    isolated.touch()
    original = user_ini.read_bytes()
    config = Path("maps/.qgsmith/configure.json")
    saved = config.read_bytes()
    assert plugin("enable", "-p", "default").exit_code != 0
    result = plugin("enable", "--isolated", "-p", "default")
    assert result.exit_code == 0, result.output
    assert isolated.read_bytes() == b"[PythonPlugins]\nmaps=true\n"
    assert user_ini.read_bytes() == original and config.read_bytes() == saved
    assert target.profile_dir.name == "default"


def test_autoload_creates_only_known_ini_and_preserves_unterminated_lines(
    sandbox,
    monkeypatch,
):
    target, ini = sandbox

    def probe(service, command):
        assert command == target.command
        return _runtime(command, "4.4.0-Auckland")

    monkeypatch.setattr(
        "qgsmith.features.qgis.service.QgisDiscoveryService.probe_command",
        probe,
    )
    ini.unlink()
    assert plugin("disable").exit_code == 0
    assert not ini.exists()
    assert plugin("enable").exit_code == 0
    assert ini.read_bytes() == b"[PythonPlugins]\nmaps=true\n"

    ini.write_bytes(b"[General]\nlocale=ru")
    assert plugin("enable").exit_code == 0
    expected = b"[General]\nlocale=ru\n[PythonPlugins]\nmaps=true\n"
    assert ini.read_bytes() == expected


@pytest.mark.parametrize(
    "version, major", [("3.44.2-Solothurn", 3), ("4.4.0-Auckland", 4)]
)
def test_fresh_isolated_profile_uses_selected_installation_version(
    sandbox,
    monkeypatch,
    version,
    major,
):
    target, _ = sandbox
    processes(monkeypatch)
    probe_calls = []

    def probe(service, command):
        probe_calls.append(command)
        return _runtime(command, version)

    monkeypatch.setattr(
        "qgsmith.features.qgis.service.QgisDiscoveryService.probe_command",
        probe,
    )
    for args in (
        ("create", "dev", "--isolated"),
        ("use", "dev", "--isolated"),
    ):
        result = runner.invoke(app, ["--project", "maps", "profile", *args])
        assert result.exit_code == 0, result.output
    assert plugin("install", "-e").exit_code == 0
    profile = Path("maps/.qgsmith/profiles/dev")
    settings_path = profile / "QGIS" / f"QGIS{major}.ini"
    probe_calls.clear()

    before = plugin("info", "--json")
    assert before.exit_code == 0, before.output
    assert json.loads(before.stdout)["data"]["enabled"] is False
    assert not settings_path.parent.exists()
    assert plugin("disable").exit_code == 0
    assert not settings_path.parent.exists()
    assert plugin("enable").exit_code == 0
    assert settings_path.read_bytes() == b"[PythonPlugins]\nmaps=true\n"
    assert probe_calls == [target.command] * 3

    after = plugin("info", "--json")
    assert after.exit_code == 0, after.output
    assert json.loads(after.stdout)["data"]["enabled"] is True
    assert plugin("disable").exit_code == 0
    assert settings_path.read_bytes() == b"[PythonPlugins]\nmaps=false\n"
    assert plugin("uninstall", "--yes").exit_code == 0
    assert not (profile / "python" / "plugins" / "maps").exists()
    assert list(settings_path.parent.iterdir()) == [settings_path]
    assert probe_calls == [target.command] * 3


@pytest.mark.parametrize("version", [None, "unknown", "4", "5.0.0"])
def test_without_verified_major_autoload_does_not_infer_from_profile_path(
    sandbox,
    monkeypatch,
    version,
):
    _, ini = sandbox
    ini.unlink()
    ini.parent.rmdir()
    processes(monkeypatch)

    def probe(service, command):
        if version is None:
            raise QgisProbeError("Runtime unavailable")
        return _runtime(command, version)

    monkeypatch.setattr(
        "qgsmith.features.qgis.service.QgisDiscoveryService.probe_command",
        probe,
    )
    result = plugin("info", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"]["enabled"] is None
    for action in ("enable", "disable"):
        result = plugin(action)
        assert result.exit_code == 1, result.output
        assert "QGIS settings file could not be identified" in result.stderr
    assert not ini.parent.exists()


def _runtime(command, version):
    root = command.executable.parent
    return QgisEnvironment(
        command,
        root,
        root / "plugins",
        version,
        QgisCommand(root / "python"),
        "3.13",
        "6.8",
        "test",
    )
