# SPDX-License-Identifier: GPL-2.0-or-later

"""Discover and close running QGIS Desktop instances."""

from __future__ import annotations

import os
import re
import select
import stat
import subprocess
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass, field, replace
from pathlib import Path

from qgsmith.features.qgis._x11 import X11Desktop, X11Error


class ProcessError(RuntimeError):
    """Report an unavailable or unsuccessful desktop operation."""


class RestartError(ProcessError):
    """Report a relaunch failure after the original instance has exited."""

    def __init__(self, message: str, *, replacement_pid: int | None = None):
        super().__init__(message)
        self.replacement_pid = replacement_pid


class _CloseInterrupted(ProcessError):
    def __init__(self, message: str, *, closed: bool) -> None:
        super().__init__(message)
        self.closed = closed


@dataclass(frozen=True)
class QgisProcess:
    """Describe a running instance; unavailable metadata is None."""

    pid: int
    title: str | None = None
    profile: str | None = None
    version: str | None = None
    devtools: bool | None = None
    executable: Path | None = None
    _identity: tuple[int, int, int, int] | None = field(
        default=None, repr=False
    )


@dataclass(frozen=True)
class ProcessInventory:
    """Report verified records and reasons the scan may be incomplete."""

    records: tuple[QgisProcess, ...]
    warnings: tuple[str, ...]


def list_processes() -> tuple[QgisProcess, ...]:
    """Return a fresh inventory of processes using the QGIS core library.

    Scan the current user's processes, including custom executables and
    headless PyQGIS clients that may use a profile. An unreadable live process
    whose use of QGIS cannot be ruled out makes the inventory incomplete.
    :raises ProcessError: If discovery is unavailable or incomplete.
    """
    return ProcessService().list()


class ProcessService:
    """Manage a selected process without silently substituting another PID."""

    def __init__(self, *, close_timeout: float = 60) -> None:
        self._close_timeout = close_timeout

    def list(self) -> tuple[QgisProcess, ...]:
        """Return an inventory that callers can use for absence checks."""
        return self._scan(require_complete=True).records

    def report(self) -> ProcessInventory:
        """Return confirmed records even when some PIDs cannot be verified."""
        return self._scan(require_complete=False)

    def find(self, pid: int) -> QgisProcess | None:
        """Inspect just one PID; raise if its QGIS identity is uncertain."""
        self._require_linux()
        return self._inspect(pid)

    @staticmethod
    def _require_linux() -> None:
        if sys.platform != "linux":
            raise ProcessError("QGIS process discovery requires Linux.")

    def _scan(self, *, require_complete: bool) -> ProcessInventory:
        self._require_linux()
        records: list[QgisProcess] = []
        warnings: list[str] = []
        try:
            for entry in Path("/proc").iterdir():
                if not entry.name.isdecimal():
                    continue
                record = self._scan_pid(
                    int(entry.name), require_complete, warnings
                )
                if record is not None:
                    records.append(record)
        except OSError as error:
            raise ProcessError(
                "Could not read the Linux process list."
            ) from error

        titles: dict[int, str] = {}
        if records:
            with suppress(X11Error), X11Desktop.connect() as desktop:
                titles = desktop.titles({record.pid for record in records})
        ordered = tuple(
            replace(record, title=titles.get(record.pid))
            for record in sorted(records, key=lambda item: item.pid)
        )
        return ProcessInventory(ordered, tuple(warnings))

    def _scan_pid(
        self, pid: int, require_complete: bool, warnings: list[str]
    ) -> QgisProcess | None:
        try:
            return self._inspect(pid)
        except ProcessError as error:
            if require_complete:
                raise
            warnings.append(str(error))
            return None

    def stop(self, target: QgisProcess) -> None:
        """Request a window close and wait for the original process to exit."""
        with self._pin(target) as (proc, waiter):
            self._close(target, proc, waiter)

    def restart(self, target: QgisProcess) -> int:
        """Close and relaunch only after validating the original invocation.

        :return: The PID of the new instance; GUI readiness is not implied.
        :raises RestartError: If the old process exited but launch failed.
        """
        with (
            self._pin(target) as (proc, waiter),
            proc.prepare_launch() as launch,
        ):
            launching = False
            try:
                self._close(target, proc, waiter)
                launching = True
                return launch.start()
            except _CloseInterrupted as error:
                if error.closed:
                    raise RestartError(
                        f"{error} No replacement was started."
                    ) from error
                raise
            except KeyboardInterrupt:
                if _did_exit(waiter.poll(0)):
                    state = (
                        "Launch may have started; run 'qgsmith qgis ps' "
                        "to check before trying again."
                        if launching
                        else "No replacement was started."
                    )
                    raise RestartError(
                        f"Restart interrupted after closing QGIS. {state} "
                        "The operation was not repeated."
                    ) from None
                raise
            except OSError as error:
                raise RestartError(
                    "Could not launch QGIS again. Start it manually."
                ) from error

    def _inspect(self, pid: int) -> QgisProcess | None:
        try:
            with _LinuxProcess.open(pid) as proc:
                return proc.record()
        except (FileNotFoundError, ProcessLookupError):
            return None
        except PermissionError as error:
            path = Path("/proc") / str(pid)
            try:
                if path.stat().st_uid != os.geteuid():
                    return None
            except (FileNotFoundError, ProcessLookupError):
                return None
            except PermissionError:
                pass
            raise ProcessError(
                f"Could not inspect PID {pid}. "
                "QGIS process inventory is incomplete."
            ) from error

    @contextmanager
    def _pin(
        self, target: QgisProcess
    ) -> Iterator[tuple[_LinuxProcess, select.poll]]:
        if target._identity is None:
            raise ProcessError(
                f"PID {target.pid} uses QGIS but is not a verified QGIS "
                "Desktop executable. Manage that process directly."
            )
        if not hasattr(os, "pidfd_open"):
            raise ProcessError(
                "Safe QGIS process control requires Linux pidfds."
            )
        try:
            with _LinuxProcess.open(target.pid) as proc, proc.lock():
                with _owned_fd(os.pidfd_open(target.pid)) as pidfd:
                    waiter = select.poll()
                    waiter.register(pidfd, select.POLLIN)
                    proc.verify(target, waiter)
                    yield proc, waiter
        except OSError as error:
            raise ProcessError(
                f"Could not verify or monitor QGIS PID {target.pid}. "
                "Run 'qgsmith qgis ps' before selecting a process again."
            ) from error

    def _close(
        self, target: QgisProcess, proc: _LinuxProcess, waiter: select.poll
    ) -> None:
        requested = False
        try:
            with X11Desktop.connect() as desktop:
                desktop.request_close(
                    target.pid, lambda: proc.verify(target, waiter)
                )
                requested = True
            exited = waiter.poll(round(self._close_timeout * 1000))
        except KeyboardInterrupt:
            closed = _did_exit(waiter.poll(0))
            if closed:
                state = f"QGIS PID {target.pid} exited."
            else:
                request = "was sent" if requested else "may have been sent"
                state = (
                    f"The close request for PID {target.pid} {request}. "
                    "Check the QGIS window for a pending prompt."
                )
            raise _CloseInterrupted(
                f"Interrupted. {state} The request was not repeated.",
                closed=closed,
            ) from None
        except X11Error as error:
            raise ProcessError(
                f"Could not close PID {target.pid}: {error}"
            ) from error

        if not _did_exit(exited):
            raise ProcessError(
                f"QGIS PID {target.pid} did not confirm exit. "
                "Check the QGIS window for a save dialog or cancelled close."
            )


_DESKTOP_NAMES = {
    "qgis",
    "qgis-bin",
    "qgis-ltr",
    "qgis-ltr-bin",
    "ngqgis",
    "ngqgis-bin",
}
_DELETED = " (deleted)"
# These narrowly identified system helpers can hide maps from their own user.
# An arbitrary process name or system path is not enough to exclude a PID.
_SYSTEM_HELPERS: dict[bytes, tuple[Path, ...]] = {
    b"systemd": (
        Path("/usr/lib/systemd/systemd"),
        Path("/lib/systemd/systemd"),
    ),
    b"kwin_wayland": (Path("/usr/bin/kwin_wayland"),),
    b"polkit-kde-auth": (Path("/usr/lib/polkit-kde-authentication-agent-1"),),
    b"gpg-agent": (Path("/usr/bin/gpg-agent"),),
    b"scdaemon": (
        Path("/usr/lib/gnupg/scdaemon"),
        Path("/usr/libexec/scdaemon"),
    ),
}
_HELPER_SCOPES = {
    b"systemd": b"init.scope",
    b"(sd-pam)": b"init.scope",
    b"kwin_wayland": b"plasma-kwin_wayland.service",
    b"polkit-kde-auth": b"plasma-polkit-agent.service",
    b"gpg-agent": b"gpg-agent.service",
    b"scdaemon": b"gpg-agent.service",
}
_CORE_LIBRARY = re.compile(
    rb"^\S+\s+r.x.\s+\S+\s+\S+\s+[1-9]\d*\s+/[^\n]*"
    rb"/lib(?:ng)?qgis_core\.so(?:\.([\d.]+))?(?: \(deleted\))?$",
    re.M,
)
_EARLY_EXIT_SECONDS = 1


def _trusted_system_file(path: Path) -> bool:
    try:
        metadata = path.stat()
    except OSError:
        return False
    return (
        stat.S_ISREG(metadata.st_mode)
        and metadata.st_uid == 0
        and not metadata.st_mode & 0o022
        and bool(metadata.st_mode & 0o111)
    )


def _did_exit(events: list[tuple[int, int]]) -> bool:
    return any(mask & select.POLLIN for _, mask in events)


@contextmanager
def _owned_fd(fd: int) -> Iterator[int]:
    try:
        yield fd
    finally:
        os.close(fd)


class _LinuxProcess:
    def __init__(self, pid: int, directory: int) -> None:
        self.pid = pid
        self.directory = directory

    @classmethod
    @contextmanager
    def open(cls, pid: int) -> Iterator[_LinuxProcess]:
        # Relative lookups through this descriptor stay attached to the
        # original /proc entry even if the numeric PID is recycled.
        with _owned_fd(os.open(f"/proc/{pid}", os.O_DIRECTORY)) as fd:
            yield cls(pid, fd)

    @contextmanager
    def lock(self) -> Iterator[None]:
        import fcntl

        try:
            fcntl.flock(self.directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ProcessError(
                f"Another qgsmith command is managing QGIS PID {self.pid}."
            ) from error
        # Closing the process directory releases the lock.
        yield

    def record(self) -> QgisProcess | None:
        directory = os.fstat(self.directory)
        if directory.st_uid != os.geteuid():
            return None
        executable = None
        with suppress(PermissionError, FileNotFoundError, ProcessLookupError):
            executable = Path(self.link("exe").removesuffix(_DELETED))
        try:
            desktop_name = (
                executable and executable.name.lower() in _DESKTOP_NAMES
            )
            stat_fields = self._stat() if desktop_name else None
            try:
                core = set(_CORE_LIBRARY.findall(self.read("maps")))
            except PermissionError:
                if self._is_system_helper(executable):
                    return None
                raise
            if not core:
                return None
            if stat_fields is None:
                stat_fields = self._stat()
            if stat_fields[0] in (b"Z", b"X"):
                return None
            identity = (
                self._desktop_identity(directory.st_ino, stat_fields)
                if desktop_name
                else None
            )
        except (OSError, ValueError) as error:
            if not self._still_exists():
                return None
            raise self._unverified() from error
        profile = None
        with suppress(PermissionError):
            profile = _explicit_profile(self.arguments()[1:])
        return QgisProcess(
            pid=self.pid,
            profile=profile,
            version=_core_version(core),
            executable=executable,
            _identity=identity,
        )

    def verify(self, target: QgisProcess, waiter: select.poll) -> None:
        try:
            current = self.record()
        except OSError:
            current = None
        if (
            current is None
            or current._identity != target._identity
            or waiter.poll(0)
        ):
            raise ProcessError(
                f"PID {target.pid} no longer identifies the selected QGIS "
                "instance. Run 'qgsmith qgis ps' again."
            )

    def _desktop_identity(
        self, directory_inode: int, stat_fields: list[bytes]
    ) -> tuple[int, int, int, int]:
        image = os.stat("exe", dir_fd=self.directory)
        return (
            directory_inode,
            int(stat_fields[19]),
            image.st_dev,
            image.st_ino,
        )

    @contextmanager
    def prepare_launch(self) -> Iterator[_Launch]:
        with ExitStack() as resources:
            try:
                arguments = self.arguments()
                executable = Path(self.link("exe"))
                cwd = Path(self.link("cwd"))
                environment = dict(
                    item.split("=", 1)
                    for item in self.strings("environ")
                    if "=" in item
                )
                self._check_launch(executable, cwd, arguments, environment)
                # Pin the image and working directory across exit and restart.
                image = resources.enter_context(
                    _owned_fd(self._open_path("exe"))
                )
                cwd_fd = resources.enter_context(
                    _owned_fd(self._open_path("cwd"))
                )
                if not os.path.samestat(executable.stat(), os.fstat(image)):
                    raise ValueError("the executable has changed")
                if not os.path.samestat(cwd.stat(), os.fstat(cwd_fd)):
                    raise ValueError("the working directory has changed")
            except (OSError, ValueError) as error:
                reason = (
                    str(error)
                    if isinstance(error, ValueError)
                    else "could not read or pin the original launch context"
                )
                raise ProcessError(
                    f"Cannot safely restart QGIS PID {self.pid}: {reason}. "
                    "Close and launch it manually."
                ) from error
            yield _Launch(
                executable, arguments[1:], cwd, environment, image, cwd_fd
            )

    def _open_path(self, name: str) -> int:
        return os.open(name, os.O_PATH, dir_fd=self.directory)

    def _check_launch(
        self,
        executable: Path,
        cwd: Path,
        arguments: tuple[str, ...],
        environment: dict[str, str],
    ) -> None:
        if (
            not arguments
            or not executable.is_absolute()
            or str(executable).endswith(_DELETED)
            or not cwd.is_dir()
            or self.link("ns/mnt") != os.readlink("/proc/self/ns/mnt")
            or self.link("root") != "/"
            or {"APPIMAGE", "FLATPAK_ID", "SNAP"} & environment.keys()
        ):
            raise ValueError(
                "the original launch environment cannot be reproduced"
            )
        _check_arguments(arguments[1:])

    def arguments(self) -> tuple[str, ...]:
        return self.strings("cmdline")

    def _stat(self) -> list[bytes]:
        fields = self.read("stat").rpartition(b")")[2].split()
        if len(fields) < 20:
            raise ValueError("incomplete Linux process stat")
        return fields

    def _is_system_helper(self, executable: Path | None) -> bool:
        name, _, fields = self.read("stat").rpartition(b")")
        comm = name.partition(b"(")[2]
        scope = _HELPER_SCOPES.get(comm)
        if not fields.split() or scope is None:
            return False
        # argv[0] and comm alone are mutable. Require the system service's
        # cgroup too, particularly when /proc/PID/exe cannot be read.
        if not self._in_user_service(scope):
            return False
        arguments = self.arguments()
        if not arguments:
            return False
        argv0 = Path(arguments[0])
        if comm == b"(sd-pam)" and argv0 == Path("(sd-pam)"):
            return (
                executable is None or executable in _SYSTEM_HELPERS[b"systemd"]
            ) and (self._has_system_parent(fields, b"systemd"))
        paths = _SYSTEM_HELPERS.get(comm, ())
        if executable is not None and executable not in paths:
            return False
        if argv0 in paths:
            return _trusted_system_file(argv0)
        return (
            comm == b"scdaemon"
            and argv0 == Path("scdaemon")
            and (
                any(_trusted_system_file(path) for path in paths)
                and self._has_system_parent(fields, b"gpg-agent")
            )
        )

    @staticmethod
    def _has_system_parent(fields: bytes, expected: bytes) -> bool:
        parts = fields.split()
        if len(parts) < 2 or not parts[1].isdigit():
            return False
        with _LinuxProcess.open(int(parts[1])) as parent:
            if parent.read("comm").strip() != expected:
                return False
            arguments = parent.arguments()
            return bool(arguments) and (
                Path(arguments[0]) in _SYSTEM_HELPERS[expected]
                and _trusted_system_file(Path(arguments[0]))
                and parent._in_user_service(_HELPER_SCOPES[expected])
            )

    def _in_user_service(self, scope: bytes) -> bool:
        uid = str(os.geteuid()).encode("ascii")
        prefix = (
            b"0::/user.slice/user-"
            + uid
            + b".slice/user@"
            + uid
            + b".service/"
        )
        return any(
            line.startswith(prefix) and line.rpartition(b"/")[2] == scope
            for line in self.read("cgroup").splitlines()
        )

    def _still_exists(self) -> bool:
        try:
            return self._stat()[0] not in (b"Z", b"X")
        except (FileNotFoundError, ProcessLookupError):
            return False
        except (OSError, ValueError):
            return True

    def _unverified(self) -> ProcessError:
        return ProcessError(
            f"Could not verify whether live PID {self.pid} uses QGIS. "
            "QGIS process inventory is incomplete."
        )

    def strings(self, name: str) -> tuple[str, ...]:
        contents = self.read(name)
        if not contents:
            return ()
        return tuple(
            os.fsdecode(value)
            for value in contents.removesuffix(b"\0").split(b"\0")
        )

    def read(self, name: str) -> bytes:
        with open(name, "rb", opener=self._open_relative) as stream:
            return stream.read()

    def _open_relative(self, name: str, flags: int) -> int:
        return os.open(name, flags, dir_fd=self.directory)

    def link(self, name: str) -> str:
        return os.readlink(name, dir_fd=self.directory)


@dataclass(frozen=True)
class _Launch:
    executable: Path
    arguments: tuple[str, ...]
    cwd: Path
    environment: dict[str, str]
    image: int
    directory: int

    def start(self) -> int:
        if not os.path.samestat(self.cwd.stat(), os.fstat(self.directory)):
            raise OSError("the working directory has changed")
        try:
            _check_arguments(self.arguments)
        except ValueError as error:
            raise OSError(
                "the launch arguments are no longer valid"
            ) from error
        # cwd is resolved before close_fds. The child can execute through
        # our pinned image without inheriting either descriptor.
        child = subprocess.Popen(
            (str(self.executable), *self.arguments),
            executable=f"/proc/{os.getpid()}/fd/{self.image}",
            cwd=f"/proc/self/fd/{self.directory}",
            env=self.environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            status = child.wait(timeout=_EARLY_EXIT_SECONDS)
        except subprocess.TimeoutExpired:
            return child.pid
        except KeyboardInterrupt:
            raise RestartError(
                f"Stopped monitoring replacement QGIS PID {child.pid}. "
                "Run 'qgsmith qgis ps' to check its state; no retry was made.",
                replacement_pid=child.pid,
            ) from None
        raise RestartError(
            f"Replacement QGIS PID {child.pid} exited during startup "
            f"(status {status}). Check the original launch options.",
            replacement_pid=child.pid,
        )


def _core_version(core: set[bytes]) -> str | None:
    versions = {
        version for version in core if re.fullmatch(rb"\d+\.\d+\.\d+", version)
    }
    return versions.pop().decode("ascii") if len(versions) == 1 else None


def _explicit_profile(arguments: tuple[str, ...]) -> str | None:
    profiles = []
    for index, option in enumerate(arguments):
        if option in ("--", "--py-args", "-F"):
            break
        if option == "--profile" and index + 1 < len(arguments):
            profiles.append(arguments[index + 1])
    if len(profiles) == 1 and _valid_profile(profiles[0]):
        return profiles[0]
    return None


def _valid_profile(value: str) -> bool:
    return (
        bool(value)
        and value not in (".", "..")
        and not any(character in value for character in ("/", "\\"))
        and not value.startswith("-")
    )


def _check_arguments(arguments: tuple[str, ...]) -> None:
    remaining = iter(arguments)
    seen = set()
    positional = False
    for argument in remaining:
        if argument == "--" and not positional:
            positional = True
            continue
        option, value = _launch_option(argument, remaining, positional)
        if option in seen:
            raise ValueError(f"duplicate {option} argument")
        _check_launch_value(option, value)
        seen.add(option)


def _launch_option(
    argument: str, remaining: Iterator[str], positional: bool
) -> tuple[str, str]:
    if positional or not argument.startswith("-"):
        return "--project", argument
    option, equals, _ = argument.partition("=")
    value_options = {
        "--profile": "--profile",
        "--profiles-path": "--profiles-path",
        "--project": "--project",
        "-S": "--profiles-path",
        "-p": "--project",
    }
    if option in value_options and not equals:
        return value_options[option], next(remaining, "")
    switches = {
        "--nologo": "--nologo",
        "-n": "--nologo",
        "--noplugins": "--noplugins",
        "-P": "--noplugins",
        "--noversioncheck": "--noversioncheck",
        "-V": "--noversioncheck",
    }
    if option in switches and not equals:
        return switches[option], ""
    if option == "--nosplash":
        raise ValueError("unsupported option --nosplash; QGIS uses --nologo")
    if option in value_options or option in switches:
        raise ValueError(f"use {option} without an equals sign")
    raise ValueError(
        "the original command contains an unsupported startup option"
    )


def _check_launch_value(option: str, value: str) -> None:
    if option == "--profile" and not _valid_profile(value):
        raise ValueError("invalid or missing --profile name")
    if option not in ("--profiles-path", "--project"):
        return
    path = Path(value)
    if not path.is_absolute():
        raise ValueError(f"{option} needs an absolute path for restart")
    if option == "--profiles-path" and not path.is_dir():
        raise ValueError("--profiles-path is no longer a directory")
    if option == "--project" and (
        path.suffix.lower() not in (".qgs", ".qgz") or not path.is_file()
    ):
        raise ValueError("expected an existing local .qgs or .qgz project")
