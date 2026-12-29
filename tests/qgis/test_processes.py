# SPDX-License-Identifier: GPL-2.0-or-later

import json
import os
import shutil
import signal
import subprocess
import sys
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import typer
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.cli.commands import qgis_processes as commands
from qgsmith.features.qgis import processes
from qgsmith.features.qgis._x11 import X11Desktop, X11Error
from qgsmith.features.qgis.processes import (
    ProcessError,
    ProcessInventory,
    ProcessService,
    QgisProcess,
    RestartError,
)


@pytest.fixture
def desktop_process(tmp_path, request):
    if sys.platform != "linux" or not hasattr(processes.os, "pidfd_open"):
        pytest.skip("Linux pidfds are required")
    # A test executable with QGIS's basename exercises /proc recognition
    # without enumerating, touching or starting a real QGIS installation.
    executable = tmp_path / getattr(request, "param", "qgis")
    shutil.copyfile(sys.executable, executable)
    executable.chmod(0o700)
    script = (
        "import signal; signal.signal(signal.SIGUSR1, lambda *_: exit(0)); "
        "print('ready', flush=True); signal.pause()"
    )
    with subprocess.Popen(
        [executable, "-c", script, "--profile", "Maps"],
        env={**os.environ, "PYTHONHOME": sys.base_prefix},
        stdout=subprocess.PIPE,
        text=True,
    ) as child:
        try:
            assert child.stdout.readline().strip() == "ready"
            yield child, executable
        finally:
            if child.poll() is None:
                child.terminate()


@pytest.fixture
def verified_desktop(desktop_process, monkeypatch):
    child, _ = desktop_process
    original = processes._LinuxProcess.read

    def read(self, name):
        if self.pid == child.pid and name == "maps":
            return (
                b"401000-402000 r-xp 0 00:01 123 /lib/libqgis_core.so.4.4.0\n"
            )
        return original(self, name)

    monkeypatch.setattr(processes._LinuxProcess, "read", read)
    return desktop_process


@pytest.fixture
def close_adapter(monkeypatch):
    @contextmanager
    def install(callback):
        class Desktop:
            def request_close(self, pid, verify):
                verify()
                callback(pid)

        yield Desktop()

    def use(callback):
        monkeypatch.setattr(
            processes.X11Desktop, "connect", lambda: install(callback)
        )

    return use


def test_renamed_python_is_not_qgis(desktop_process):
    child, _ = desktop_process
    assert ProcessService()._inspect(child.pid) is None


@pytest.mark.parametrize(
    "desktop_process", ["maps-desktop", "python"], indirect=True
)
def test_nonstandard_core_consumer_is_visible_but_cannot_be_controlled(
    verified_desktop, close_adapter, monkeypatch
):
    child, executable = verified_desktop
    original_iterdir = Path.iterdir

    def iterdir(path):
        if path == Path("/proc"):
            return iter((path / str(child.pid),))
        return original_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    monkeypatch.delenv("DISPLAY", raising=False)
    records = processes.list_processes()
    assert len(records) == 1
    target = records[0]
    assert target.pid == child.pid and target.executable == executable
    assert target.profile == "Maps" and target.version == "4.4.0"
    requests = []
    close_adapter(requests.append)
    service = ProcessService()
    for action in (service.stop, service.restart):
        with pytest.raises(ProcessError, match="not a verified QGIS Desktop"):
            action(target)
    assert requests == []
    assert child.poll() is None


def test_stop_pins_identity_and_waits_for_exit(
    verified_desktop, close_adapter
):
    child, executable = verified_desktop
    service = ProcessService(close_timeout=5)
    target = service._inspect(child.pid)
    assert target is not None
    assert target.executable == executable
    assert target.profile == "Maps"
    assert target.version == "4.4.0"
    requests = []

    def close(pid):
        requests.append(pid)
        child.send_signal(signal.SIGUSR1)

    close_adapter(close)
    with pytest.raises(ProcessError, match="no longer identifies"):
        service.stop(replace(target, _identity=(0, 0, 0, 0)))
    assert requests == []
    service.stop(target)
    assert requests == [child.pid]
    assert child.poll() == 0


def test_restart_refuses_unverified_arguments_before_close(
    verified_desktop, close_adapter
):
    child, _ = verified_desktop
    service = ProcessService()
    target = service._inspect(child.pid)
    assert target is not None
    requests = []
    close_adapter(requests.append)

    with pytest.raises(ProcessError, match="Cannot safely restart"):
        service.restart(target)
    assert requests == []
    assert child.poll() is None


@pytest.mark.parametrize(
    "close_result", ["exit", "veto", "interrupt", "error"]
)
def test_restart_needs_confirmed_exit(
    verified_desktop, close_adapter, monkeypatch, close_result
):
    child, _ = verified_desktop
    service = ProcessService(close_timeout=5 if close_result != "veto" else 0)
    target = service._inspect(child.pid)
    assert target is not None
    events = []

    class Launch:
        def start(self):
            assert child.poll() == 0
            events.append("launch")
            if close_result == "error":
                raise OSError("test spawn failed")
            return 987

    @contextmanager
    def prepare_launch(self):
        events.append("prepare")
        yield Launch()

    def close(pid):
        assert pid == child.pid
        events.append("close")
        if close_result == "interrupt":
            raise KeyboardInterrupt
        if close_result in ("exit", "error"):
            child.send_signal(signal.SIGUSR1)

    monkeypatch.setattr(
        processes._LinuxProcess, "prepare_launch", prepare_launch
    )
    close_adapter(close)
    if close_result == "veto":
        with pytest.raises(ProcessError, match="did not confirm exit"):
            service.restart(target)
    elif close_result == "interrupt":
        with pytest.raises(
            ProcessError, match="may have been sent.*not repeated"
        ):
            service.restart(target)
    elif close_result == "error":
        with pytest.raises(RestartError, match="Start it manually"):
            service.restart(target)
    else:
        assert service.restart(target) == 987
    assert events[:2] == ["prepare", "close"]
    assert (events[2:] == ["launch"]) == (close_result in ("exit", "error"))


def test_launch_accepts_only_supported_arguments(tmp_path):
    project = tmp_path / "test project.qgz"
    project.touch()
    processes._check_arguments(
        (
            "--profile",
            "Maps",
            "--noplugins",
            "--noversioncheck",
            "--nologo",
            "--",
            str(project),
        ),
    )
    for arguments in (
        ("--code", "script.py"),
        ("--profile", "Maps", "--profile", "Another"),
        ("--profiles-path", "missing"),
        ("--project", "missing.qgz"),
        ("--profile", "../Maps"),
    ):
        with pytest.raises(ValueError):
            processes._check_arguments(arguments)
    with pytest.raises(ValueError, match="--nosplash.*--nologo"):
        processes._check_arguments(("--nosplash",))
    with pytest.raises(ValueError) as failure:
        processes._check_arguments(("--unknown=secret-value",))
    assert "secret-value" not in str(failure.value)
    with pytest.raises(ValueError, match="--project needs an absolute path"):
        processes._check_arguments((project.name,))


@pytest.mark.parametrize(
    "desktop_process", ["qgis", "maps-desktop"], indirect=True
)
def test_inventory_distinguishes_unreadable_live_candidate(
    desktop_process, monkeypatch
):
    child, _ = desktop_process
    original = processes._LinuxProcess.read
    original_iterdir = Path.iterdir

    def iterdir(path):
        if path == Path("/proc"):
            return iter((path / str(child.pid),))
        return original_iterdir(path)

    def blocked(self, name):
        if self.pid == child.pid and name in ("stat", "maps"):
            raise PermissionError("test denied")
        return original(self, name)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    monkeypatch.setattr(processes._LinuxProcess, "read", blocked)
    with pytest.raises(ProcessError, match="inventory is incomplete"):
        processes.list_processes()
    child.send_signal(signal.SIGUSR1)
    assert child.wait(timeout=5) == 0
    assert processes.list_processes() == ()


@pytest.mark.parametrize("status", [0, 7])
def test_early_relaunch_exit_is_partial_failure(tmp_path, monkeypatch, status):
    directory = os.open(tmp_path, os.O_DIRECTORY)
    child = SimpleNamespace(pid=99, wait=lambda **_: status)
    monkeypatch.setattr(processes.subprocess, "Popen", lambda *a, **k: child)
    launch = processes._Launch(Path("/qgis"), (), tmp_path, {}, 0, directory)
    try:
        with pytest.raises(RestartError, match=f"status {status}") as failure:
            launch.start()
        assert failure.value.replacement_pid == 99
    finally:
        os.close(directory)


def test_x11_requires_explicit_normal_type_and_no_transient(monkeypatch):
    desktop = X11Desktop(None, 0, 0)
    monkeypatch.setattr(desktop, "_atom", lambda name: 7)
    properties = {}
    monkeypatch.setattr(
        desktop, "_property", lambda _, name, *a: properties.get(name)
    )
    assert not desktop._is_main_window(1)
    properties[b"_NET_WM_WINDOW_TYPE"] = (7).to_bytes(4, sys.byteorder)
    assert desktop._is_main_window(1)
    properties[b"WM_TRANSIENT_FOR"] = (2).to_bytes(4, sys.byteorder)
    assert not desktop._is_main_window(1)
    properties.clear()
    properties[b"_NET_WM_WINDOW_TYPE"] = b"\x05\0\0\0\x07\0\0\0"
    assert not desktop._is_main_window(1)


def test_x11_property_read_error_is_not_absence(monkeypatch):
    xcb = SimpleNamespace(
        property=lambda *a: 1, property_reply=lambda *a: None
    )
    desktop = X11Desktop(xcb, 0, 0)
    monkeypatch.setattr(desktop, "_atom", lambda name: 7)
    with pytest.raises(X11Error, match="Could not read X11 property"):
        desktop._is_main_window(1)


def test_cli_inventory_and_pid_selection(monkeypatch):
    records = (
        QgisProcess(17, "Maps", "Work", executable=Path("/opt/qgis")),
        QgisProcess(19, "Second project"),
    )
    monkeypatch.setattr(commands, "list_processes", lambda: records)
    monkeypatch.setattr(
        ProcessService,
        "report",
        lambda self: ProcessInventory(records, ("Inventory is incomplete",)),
    )
    monkeypatch.setattr(
        ProcessService,
        "find",
        lambda self, pid: next(
            (record for record in records if record.pid == pid), None
        ),
    )
    closed = []
    monkeypatch.setattr(
        ProcessService, "stop", lambda self, item: closed.append(item)
    )
    runner = CliRunner()

    result = runner.invoke(app, ["qgis", "ps", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["schemaVersion"] == 1
    assert data["warnings"] == ["Inventory is incomplete"]
    assert data["data"][0] == {
        "pid": 17,
        "title": "Maps",
        "profile": "Work",
        "version": None,
        "devTools": None,
        "executable": "/opt/qgis",
    }
    result = runner.invoke(app, ["qgis", "stop", "--no-input"])
    assert result.exit_code == 2 and "--pid" in result.stderr
    assert closed == []

    def incomplete():
        raise ProcessError("Unrelated process could not be inspected")

    monkeypatch.setattr(commands, "list_processes", incomplete)
    result = runner.invoke(app, ["qgis", "stop", "--pid", "19", "--json"])
    assert result.exit_code == 0, result.output
    assert closed == [records[1]]
    assert json.loads(result.stdout)["data"] == {"pid": 19}


def test_cli_cancelled_interactive_selection_changes_nothing(monkeypatch):
    records = (
        QgisProcess(
            17, "First", "Maps", "4.4.0", executable=Path("/opt/qgis")
        ),
        QgisProcess(19, "Second"),
    )
    monkeypatch.setattr(commands, "list_processes", lambda: records)
    monkeypatch.setattr(commands.Output, "can_prompt", lambda *_: True)
    closed = []
    monkeypatch.setattr(
        ProcessService, "restart", lambda self, item: closed.append(item)
    )

    def cancel(output, title, labels):
        assert labels == [
            "17  First  ·  Profile: Maps  ·  QGIS 4.4.0  ·  /opt/qgis",
            "19  Second",
        ]
        raise typer.Abort()

    monkeypatch.setattr(commands, "choose", cancel)
    result = CliRunner().invoke(app, ["qgis", "restart"])
    assert result.exit_code == 1
    assert closed == []


def test_cli_restart_reports_a_partial_failure_as_json(monkeypatch):
    monkeypatch.setattr(
        ProcessService, "find", lambda self, pid: QgisProcess(pid)
    )

    def fail_after_close(self, item):
        raise RestartError("Could not relaunch QGIS")

    monkeypatch.setattr(ProcessService, "restart", fail_after_close)
    result = CliRunner().invoke(
        app, ["qgis", "restart", "--pid", "17", "--json"]
    )
    assert result.exit_code == 3
    assert json.loads(result.stdout)["data"] == {
        "pid": None,
        "closedPid": 17,
        "recovery": "Could not relaunch QGIS",
    }


def test_report_keeps_known_pids_and_strict_list_rejects_unknown(monkeypatch):
    original_iterdir = Path.iterdir
    record = QgisProcess(20)

    def iterdir(path):
        if path == Path("/proc"):
            return iter((path / "19", path / "20"))
        return original_iterdir(path)

    def inspect(self, pid):
        if pid == 19:
            raise ProcessError("Could not inspect PID 19")
        return record

    monkeypatch.setattr(Path, "iterdir", iterdir)
    monkeypatch.setattr(ProcessService, "_inspect", inspect)
    monkeypatch.delenv("DISPLAY", raising=False)
    assert ProcessService().report() == ProcessInventory(
        (record,), ("Could not inspect PID 19",)
    )
    assert ProcessService().find(20) == record
    with pytest.raises(ProcessError, match="PID 19"):
        processes.list_processes()


@pytest.mark.parametrize(
    "argv0, expected",
    [
        ("/usr/lib/systemd/systemd", True),
        ("/tmp/systemd", False),
        ("systemd", False),
    ],
)
def test_system_helper_needs_corroborating_executable(
    monkeypatch, argv0, expected
):
    proc = processes._LinuxProcess(19, -1)
    monkeypatch.setattr(
        proc, "read", lambda name: b"19 (systemd) S 1 other fields"
    )
    monkeypatch.setattr(proc, "arguments", lambda: (argv0,))
    monkeypatch.setattr(processes, "_trusted_system_file", lambda path: True)
    monkeypatch.setattr(
        proc, "_in_user_service", lambda scope: scope == b"init.scope"
    )
    assert proc._is_system_helper(None) is expected
    assert not proc._is_system_helper(Path("/tmp/custom-qgis"))
    monkeypatch.setattr(proc, "_in_user_service", lambda scope: False)
    assert not proc._is_system_helper(None)


@pytest.mark.parametrize("between_close_and_launch", [False, True])
def test_restart_interrupt_never_repeats_close_or_launch(
    verified_desktop, close_adapter, monkeypatch, between_close_and_launch
):
    child, _ = verified_desktop
    service = ProcessService()
    target = service._inspect(child.pid)
    assert target is not None
    requests = []

    def close(pid):
        requests.append(pid)

    @contextmanager
    def prepare_launch(self):
        def unexpected_launch():
            pytest.fail("Interrupted restart attempted a launch")

        yield SimpleNamespace(start=unexpected_launch)

    close_adapter(close)
    monkeypatch.setattr(
        processes._LinuxProcess, "prepare_launch", prepare_launch
    )
    if between_close_and_launch:

        def close_then_interrupt(target, proc, waiter):
            close(target.pid)
            child.send_signal(signal.SIGUSR1)
            assert child.wait(timeout=5) == 0
            raise KeyboardInterrupt

        monkeypatch.setattr(service, "_close", close_then_interrupt)
        expected = RestartError
        message = "No replacement was started.*not repeated"
    else:

        class Poll:
            def register(self, fd, mask):
                pass

            def poll(self, timeout):
                if timeout:
                    raise KeyboardInterrupt
                return []

        monkeypatch.setattr(processes.select, "poll", Poll)
        expected = ProcessError
        message = "was sent.*not repeated"
    with pytest.raises(expected, match=message):
        service.restart(target)
    assert requests == [child.pid]
