# SPDX-License-Identifier: GPL-2.0-or-later

import json
import os
import shlex
import subprocess
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
import test_commands

from qgsmith.features.plugin import autoload
from qgsmith.features.plugin.session import (
    PluginSession,
    SessionProcess,
    SessionUnavailable,
)
from qgsmith.features.project.configuration import (
    Configuration,
    ConfigurationCache,
)

plugin = test_commands.plugin
sandbox = test_commands.sandbox


def test_named_profile_is_under_configured_profiles_container(sandbox):
    target, _ = sandbox
    correct = target.profiles_root / "profiles" / "demo"
    decoy = target.profiles_root / "demo"
    for path in (correct, decoy):
        (path / "QGIS").mkdir(parents=True)
        (path / "QGIS" / "QGIS4.ini").touch()
    result = plugin("enable", "--profile", "demo", "--user", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"]["profile"] == str(correct)
    assert (correct / "QGIS" / "QGIS4.ini").read_bytes() == (
        b"[PythonPlugins]\nmaps=true\n"
    )
    assert (decoy / "QGIS" / "QGIS4.ini").read_bytes() == b""


def test_nested_user_profile_is_ambiguous_with_same_isolated_name(sandbox):
    target, _ = sandbox
    user = target.profiles_root / "profiles" / "demo" / "QGIS"
    isolated = Path("maps/.qgsmith/profiles/demo/QGIS")
    for settings in (user, isolated):
        settings.mkdir(parents=True)
        (settings / "QGIS4.ini").touch()
    result = plugin("enable", "--profile", "demo")
    assert result.exit_code == 1 and "exists in both scopes" in result.stderr
    for settings in (user, isolated):
        assert (settings / "QGIS4.ini").read_bytes() == b""


@pytest.mark.parametrize("link", ["profile", "plugins"])
@pytest.mark.parametrize("selection", ["explicit", "implicit", "saved"])
def test_redirected_profile_or_plugins_are_rejected(sandbox, link, selection):
    target, _ = sandbox
    isolated_root = Path.cwd() / "maps" / ".qgsmith" / "profiles"
    directory = isolated_root / "demo"
    plugins = directory / "python" / "plugins"
    outside = Path.cwd() / "outside"
    outside.mkdir()
    if link == "profile":
        isolated_root.mkdir()
        directory.symlink_to(outside, target_is_directory=True)
    else:
        plugins.parent.mkdir(parents=True)
        plugins.symlink_to(outside, target_is_directory=True)
    args = ["--profile", "demo"]
    if selection == "explicit":
        args.append("--isolated")
    if selection == "saved":
        args.clear()
        saved = replace(
            target,
            profile="demo",
            profile_dir=directory,
            profiles_root=isolated_root,
            plugins_dir=plugins,
        )
        ConfigurationCache(Path.cwd() / "maps").write(
            Configuration({"vanilla": saved}, "vanilla")
        )

    for action, extra in (
        ("install", []),
        ("uninstall", ["--yes"]),
        ("info", []),
    ):
        result = plugin(action, *args, *extra)
        assert result.exit_code == 1, result.output
        assert "Unsafe QGIS profile path" in result.stderr
    assert not list(outside.iterdir())
    assert not Path("maps/build").exists()


@pytest.mark.parametrize("as_error", [False, True])
def test_install_now_rejects_unknown_loaded_state_before_changes(
    sandbox,
    monkeypatch,
    as_error,
):
    target, _ = sandbox
    transport = Mock()
    if as_error:
        transport.loaded.side_effect = SessionUnavailable("Cannot read state")
    else:
        transport.loaded.return_value = None
    process = SessionProcess(41, "QGIS", target.profile_dir)
    monkeypatch.setattr(
        "qgsmith.cli.commands.plugin.plugin_session",
        lambda path, package: PluginSession(
            path, package, lambda: (process,), transport
        ),
    )
    result = plugin("install", "--now")
    assert result.exit_code == 1, result.output
    assert "state" in result.stderr
    assert not (target.plugins_dir / "maps").exists()
    assert not Path("maps/build").exists()
    transport.loaded.assert_called_once_with(process, "maps")
    transport.apply.assert_not_called()


def test_autoload_reads_after_lock_and_keeps_intervening_writer(
    sandbox,
    monkeypatch,
):
    _, ini = sandbox
    original_lock = autoload.settings_lock

    @contextmanager
    def writer_first(path):
        with original_lock(path):
            path.write_bytes(b"[PythonPlugins]\nother=true\n")
        with original_lock(path):
            yield

    monkeypatch.setattr(autoload, "settings_lock", writer_first)
    result = plugin("enable")
    assert result.exit_code == 0, result.output
    assert ini.read_bytes() == b"[PythonPlugins]\nother=true\nmaps=true\n"
    assert not ini.with_suffix(".ini.lock").exists()


def test_autoload_uses_real_qsettings_lock_and_preserves_values(
    sandbox,
    monkeypatch,
    tmp_path,
):
    _, ini = sandbox
    qgis_python = os.environ.get("QGSMITH_TEST_PYQGIS")
    if not qgis_python:
        pytest.skip("Set QGSMITH_TEST_PYQGIS to a PyQGIS interpreter")
    home = tmp_path / "isolated-home"
    home.mkdir()
    environment = {
        **os.environ,
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home),
        "XDG_DATA_HOME": str(home),
        "XDG_CACHE_HOME": str(home),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    setup = """
from pathlib import Path
import sys
from qgis.PyQt.QtCore import QCoreApplication, QLockFile, QSettings
app = QCoreApplication([])
path = Path(sys.argv[1])
lock = QLockFile(str(path) + '.lock')
settings = QSettings(str(path), QSettings.Format.IniFormat)
"""
    command = [*shlex.split(qgis_python), "-c"]

    def qt(script):
        return subprocess.run(
            [*command, setup + script, str(ini)],
            capture_output=True,
            text=True,
            env=environment,
            timeout=10,
            check=True,
        )

    ini.unlink()
    qt("""
settings.setValue('unrelated/value', ['two', 'values'])
settings.setValue('PythonPlugins/other', True)
settings.sync()
assert settings.status() == QSettings.Status.NoError
""")
    original = ini.read_bytes()
    with subprocess.Popen(
        [
            *command,
            setup + "assert lock.tryLock(0)\n"
            "print('locked', flush=True)\nsys.stdin.read()\nlock.unlock()\n",
            str(ini),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=environment,
    ) as qt_writer:
        try:
            assert qt_writer.stdout is not None
            assert qt_writer.stdout.readline().strip() == "locked"
            result = plugin("enable")
            assert (
                result.exit_code == 1
                and "settings are locked" in result.stderr
            )
            assert ini.read_bytes() == original
        finally:
            assert qt_writer.stdin is not None
            qt_writer.stdin.close()
            assert qt_writer.wait(timeout=10) == 0

    commit = autoload.commit_files

    def check_qt_is_excluded(files):
        qt("assert not lock.tryLock(0)\n")
        return commit(files)

    monkeypatch.setattr(autoload, "commit_files", check_qt_is_excluded)
    for action, enabled in (("enable", True), ("disable", False)):
        result = plugin(action)
        assert result.exit_code == 0, result.output
        qt(f"""
assert settings.value('PythonPlugins/maps', type=bool) is {enabled}
assert settings.value('PythonPlugins/other', type=bool) is True
assert settings.value('unrelated/value') == ['two', 'values']
""")
    assert not ini.with_suffix(".ini.lock").exists()
