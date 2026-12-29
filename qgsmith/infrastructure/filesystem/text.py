# SPDX-License-Identifier: GPL-2.0-or-later

"""Safe filesystem operations used by feature services."""

import ctypes
import hashlib
import os
import re
import shutil
import stat
import tempfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

_SUPPORTS_CONFINED_WRITES = (
    hasattr(os, "O_DIRECTORY")
    and hasattr(os, "O_NOFOLLOW")
    and hasattr(os, "fchmod")
    and {os.open, os.mkdir, os.rmdir, os.rename, os.unlink, os.stat, os.link}
    <= os.supports_dir_fd
    and os.stat in os.supports_follow_symlinks
)
_WINDOWS = os.name == "nt"
_Cleanup = Callable[..., None]


@dataclass
class _PreparedWrite:
    """One temporary replacement and optional backup for a target file."""

    path: Path
    temporary_path: Path
    backup_path: Path | None
    directory: int | None = None
    display_path: Path | None = None
    before: tuple[int, ...] | None = None
    published: tuple[int, ...] | None = None
    keep_backup: bool = False
    content_digest: bytes | None = None

    def publish(self) -> None:
        self.content_digest = self._digest(self.temporary_path)
        self.before = _file_snapshot(
            os.stat(
                self.temporary_path,
                dir_fd=self.directory,
                follow_symlinks=False,
            )
        )
        if self.directory is not None:
            try:
                os.link(
                    self.temporary_path,
                    self.path,
                    src_dir_fd=self.directory,
                    dst_dir_fd=self.directory,
                    follow_symlinks=False,
                )
            except FileExistsError as error:
                raise FileExistsError(
                    f"Scaffold path already exists: {self.display_path}"
                ) from error
        else:
            AtomicTextWriter._check_target(self.path)
            os.replace(self.temporary_path, self.path)
        current = self._stat(self.path)
        if current is None or not self._matches(current):
            raise OSError(f"Published file changed: {self.path}")
        self.published = _file_snapshot(current)

    def restore(self) -> None:
        if self.before is None:
            return
        current = self._stat(self.path)
        if current is None or not self._matches(current):
            if self.published is None and not self._was_published(
                self.before, current
            ):
                return
            if current is None and self.backup_path is None:
                return
            raise OSError("published file changed; left in place")
        self._restore_without_replacing(current)

    def _restore_without_replacing(self, current: os.stat_result) -> None:
        # Move first, then verify the object we actually acquired. A second
        # writer can take the name at any time; restoration must be exclusive.
        parent = self.path.parent
        recovery = parent / f".qgsmith-recovery-{uuid4().hex}"
        os.mkdir(recovery, mode=0o700, dir_fd=self.directory)
        saved = recovery / self.path.name
        try:
            self._take_for_rollback(saved, current)
            if self.backup_path is not None:
                self._restore_exclusive(self.backup_path)
            _unlink_if_present(saved, self.directory)
        except (OSError, KeyboardInterrupt) as error:
            if self._stat(saved) is not None:
                location = (
                    self.display_path or self.path
                ).parent / recovery.name
                reason = str(error) or type(error).__name__
                raise OSError(
                    f"{reason}; file retained at {location / saved.name}"
                ) from error
            raise
        finally:
            if self._stat(saved) is None:
                os.rmdir(recovery, dir_fd=self.directory)

    def _take_for_rollback(self, saved: Path, current: os.stat_result) -> None:
        if self.directory is None:
            os.replace(self.path, saved)
        else:
            os.replace(
                self.path,
                saved,
                src_dir_fd=self.directory,
                dst_dir_fd=self.directory,
            )
        moved = self._stat(saved)
        if (
            moved is not None
            and _file_snapshot(moved)[:-1] == _file_snapshot(current)[:-1]
            and self._digest(saved) == self.content_digest
        ):
            return
        self._restore_exclusive(saved)
        raise OSError(
            "published file changed during rollback; restored competing file"
        )

    def _restore_exclusive(self, source: Path) -> None:
        if _WINDOWS:
            os.rename(source, self.path)
            return
        os.link(
            source,
            self.path,
            src_dir_fd=self.directory,
            dst_dir_fd=self.directory,
            follow_symlinks=False,
        )
        # A POSIX hard link leaves the source in place until the new name
        # exists. Do not chmod either name: they now refer to the same inode.
        os.unlink(source, dir_fd=self.directory)

    def _digest(self, path: Path) -> bytes:
        def open_relative(name, flags):
            return os.open(
                name,
                flags | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=self.directory,
            )

        digest = hashlib.sha256()
        with open(path, "rb", opener=open_relative) as stream:
            for block in iter(lambda: stream.read(65536), b""):
                digest.update(block)
        return digest.digest()

    def cleanup_backup(self) -> None:
        if self.backup_path is not None and not self.keep_backup:
            _unlink_if_present(self.backup_path)

    def rollback_failure(self, error: BaseException) -> str:
        self.keep_backup = True
        reason = str(error) or type(error).__name__
        if self.backup_path is not None:
            reason += f"; backup retained at {self.backup_path}"
        return f"{self.display_path or self.path}: {reason}"

    def _stat(self, path: Path) -> os.stat_result | None:
        try:
            return os.stat(path, dir_fd=self.directory, follow_symlinks=False)
        except FileNotFoundError:
            return None

    def _matches(self, current: os.stat_result) -> bool:
        snapshot = _file_snapshot(current)
        if self.published is not None:
            return self.published == snapshot
        # A rename or link can change ctime before publish() returns.
        return self.before is not None and self.before[:-1] == snapshot[:-1]

    def _was_published(
        self, before: tuple[int, ...], current: os.stat_result | None
    ) -> bool:
        if current is not None and before[:2] == (
            current.st_dev,
            current.st_ino,
        ):
            return True
        return (
            self.directory is None and self._stat(self.temporary_path) is None
        )


class AtomicTextWriter:
    """Own atomic UTF-8 replacement of project files."""

    def write(self, path: Path, content: str) -> None:
        """Atomically replace a text file, creating its parent directory."""
        self.write_many(((path, content),))

    def write_many(
        self,
        files: tuple[tuple[Path, str], ...],
        *,
        modes: Mapping[Path, int] | None = None,
    ) -> None:
        """Write related files with guarded rollback on failure.

        :param modes: Optional permission overrides for the replacements.
        :raises OSError: If writing or rollback fails. The error names any
            backups and displaced files retained for recovery. Rollback moves
            the current entry aside before validating it and restores only
            to a vacant name. It does not lock out other writers.
        """
        _check_duplicates(files)
        for path, _ in files:
            self._check_target(path)
        modes = modes or {}
        with _staging() as cleanup:
            prepared = [
                self._prepare_one(path, content, cleanup, modes.get(path))
                for path, content in files
            ]
            _publish(prepared)

    @contextmanager
    def confined(
        self, root: Path
    ) -> Iterator["_ConfinedTextWriter | _WindowsTextWriter"]:
        """Create only new scaffold files below an absolute root.

        Symlinks are refused, including in ancestors of the root. Directory
        descriptors protect reads, writes, rollback and cleanup from path
        substitution. They do not prevent another process with write access
        from moving an already-open directory or modifying the same files.
        On Windows, pinned local directories support exclusive creation only.
        Other platforms without directory descriptors fail before writing.
        """
        if not root.is_absolute() or ".." in root.parts:
            raise ValueError(f"Expected an absolute write root: {root}")
        with ExitStack() as directories:
            if os.name == "nt":
                yield _WindowsTextWriter(root, directories)
                return
            if _SUPPORTS_CONFINED_WRITES:
                yield _ConfinedTextWriter(root, directories)
                return
            raise OSError(
                "Safe scaffold writes are unavailable on this platform"
            )

    @staticmethod
    def _check_target(path: Path) -> os.stat_result | None:
        try:
            info = path.lstat()
        except FileNotFoundError:
            return None
        if is_redirecting_entry(info) or not stat.S_ISREG(info.st_mode):
            raise OSError(
                f"Unsafe write target (expected a regular file): {path}"
            )
        return info

    @staticmethod
    def _prepare_one(
        path: Path, content: str, cleanup: _Cleanup, mode: int | None
    ) -> _PreparedWrite:
        path.parent.mkdir(parents=True, exist_ok=True)
        original = AtomicTextWriter._check_target(path)
        if mode is None:
            mode = original.st_mode & 0o777 if original is not None else 0o644
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            cleanup(_unlink_if_present, temporary_path)
            temporary_file.write(content)
        os.chmod(temporary_path, mode)
        prepared = _PreparedWrite(path, temporary_path, None)
        if original is not None:
            AtomicTextWriter._backup(prepared, cleanup)
        return prepared

    @staticmethod
    def _backup(prepared: _PreparedWrite, cleanup: _Cleanup) -> None:
        path = prepared.path
        with tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as backup_file:
            prepared.backup_path = Path(backup_file.name)
            cleanup(prepared.cleanup_backup)
        shutil.copy2(path, prepared.backup_path)


class _ConfinedTextWriter:
    """Keep every directory descriptor open through publication and cleanup."""

    def __init__(self, root: Path, directories: ExitStack):
        self._root = root
        self._directories = directories
        self._opened: dict[Path, int] = {}
        self._open_directory(root)

    @contextmanager
    def lock(self, name: str) -> Iterator[None]:
        """Exclude other scaffold writers using a lock below the root."""
        if Path(name).name != name or name in ("", ".", ".."):
            raise ValueError(f"Expected a single lock directory name: {name}")
        directory = self._opened[self._root]
        try:
            os.mkdir(name, dir_fd=directory)
        except FileExistsError as error:
            raise OSError(
                f"Scaffold write is locked: {self._root / name}"
            ) from error
        try:
            yield
        finally:
            os.rmdir(name, dir_fd=directory)

    def write_many(
        self,
        files: tuple[tuple[Path, str], ...],
    ) -> None:
        """Publish new files without overwriting late conflicts."""
        _check_duplicates(files)
        for path, _ in files:
            if not path.is_relative_to(self._root) or ".." in path.parts:
                raise ValueError(f"Path outside write root: {path}")
            self._open_directory(path.parent)
        self._verify_directories()
        with _staging() as cleanup:
            prepared = [
                self._prepare_one(path, content, cleanup)
                for path, content in files
            ]
            _publish(prepared, self._verify_directories)

    def _open_directory(self, path: Path) -> int:
        if path in self._opened:
            return self._opened[path]
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        if path == path.parent:
            descriptor = os.open(path, flags)
        else:
            parent = self._open_directory(path.parent)
            try:
                descriptor = os.open(path.name, flags, dir_fd=parent)
            except FileNotFoundError:
                try:
                    os.mkdir(path.name, dir_fd=parent)
                except FileExistsError:
                    pass
                descriptor = os.open(path.name, flags, dir_fd=parent)
        self._directories.callback(os.close, descriptor)
        self._opened[path] = descriptor
        return descriptor

    def _verify_directories(self) -> None:
        for path in self._opened:
            self._verify_directory(path)

    def _verify_directory(self, path: Path) -> None:
        if path.parent == path:
            return
        parent = self._opened[path.parent]
        original = os.fstat(self._opened[path])
        current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if not os.path.samestat(original, current):
            raise OSError(f"Scaffold directory changed: {path}")

    def _prepare_one(
        self,
        path: Path,
        content: str,
        cleanup: _Cleanup,
    ) -> _PreparedWrite:
        directory = self._opened[path.parent]
        target = Path(path.name)
        name, descriptor = _temporary(directory, cleanup)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(content)
            os.fchmod(stream.fileno(), 0o644)
        return _PreparedWrite(target, name, None, directory, display_path=path)


class _WindowsTextWriter:
    """Create new files with pinned ancestors and handle-based rollback."""

    def __init__(self, root: Path, directories: ExitStack):
        self._api = _WindowsFileApi()
        self._api.check_root(root)
        self._root = root
        self._directories = directories
        self._opened: dict[Path, int] = {}
        self._pin(root)

    @contextmanager
    def lock(self, name: str) -> Iterator[None]:
        """Exclude other scaffold writers with an exclusive temporary file."""
        self._api.check_name(name)
        with ExitStack() as cleanup:
            self._api.create_file(
                self._root / name,
                self._opened[self._root],
                cleanup,
                delete=True,
            )
            yield

    def write_many(
        self,
        files: tuple[tuple[Path, str], ...],
    ) -> None:
        """Create files exclusively, deleting only our own handles on error."""
        _check_duplicates(files)
        for path, _ in files:
            if not path.is_relative_to(self._root) or path == self._root:
                raise ValueError(f"Path outside write root: {path}")
            self._api.check_name(path.name)
            self._pin(path.parent)
        with ExitStack() as handles, ExitStack() as rollback:
            for path, content in files:
                self._create_one(path, content, handles, rollback)
            rollback.pop_all()

    def _create_one(
        self, path: Path, content: str, handles: ExitStack, rollback: ExitStack
    ) -> None:
        descriptor = self._api.create_file(
            path, self._opened[path.parent], handles, rollback=rollback
        )
        with open(descriptor, "w", encoding="utf-8", closefd=False) as stream:
            stream.write(content)

    def _pin(self, path: Path) -> None:
        if path in self._opened:
            return
        if path.parent != path:
            self._api.check_name(path.name)
            self._pin(path.parent)
        self._opened[path] = self._api.pin_directory(
            path, self._opened.get(path.parent), self._directories
        )


class _UnicodeString(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.USHORT),
        ("capacity", wintypes.USHORT),
        ("buffer", wintypes.LPWSTR),
    ]


class _ObjectAttributes(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.ULONG),
        ("root", wintypes.HANDLE),
        ("name", ctypes.POINTER(_UnicodeString)),
        ("flags", wintypes.ULONG),
        ("security", wintypes.LPVOID),
        ("quality_of_service", wintypes.LPVOID),
    ]


class _IoStatusBlock(ctypes.Structure):
    _fields_ = [("status", ctypes.c_void_p), ("information", ctypes.c_size_t)]


class _WindowsFileApi:
    """Keep Win32 constants, handles and reparse checks at the OS boundary."""

    _GENERIC_WRITE = 0x40000000
    _SYNCHRONIZE = 0x100000
    _READ_ATTRIBUTES = 0x80
    _LIST_DIRECTORY = 1
    _DELETE = 0x10000
    _SHARE_READ = 1
    _OPEN_EXISTING = 3
    _OPEN_REPARSE_POINT = 0x00200000
    _BACKUP_SEMANTICS = 0x02000000
    _NT_CREATE = 2
    _NT_OPEN_IF = 3
    _NT_DIRECTORY = 1
    _NT_SYNCHRONOUS = 0x20
    _NT_NON_DIRECTORY = 0x40
    _NT_DELETE_ON_CLOSE = 0x1000
    _OBJ_CASE_INSENSITIVE = 0x40
    _OBJ_DONT_REPARSE = 0x1000
    _ATTRIBUTE_DIRECTORY = 0x10
    _ATTRIBUTE_REPARSE_POINT = 0x400
    _FILE_ATTRIBUTE_TAG_INFO = 9
    _FILE_DISPOSITION_INFO = 4
    _LOCAL_DRIVE_TYPES = (2, 3)  # Removable, fixed.

    def __init__(self):
        import msvcrt

        self._msvcrt = msvcrt
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._create = kernel.CreateFileW
        self._create.argtypes = (
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        )
        self._create.restype = wintypes.HANDLE
        self._close = kernel.CloseHandle
        self._close.argtypes = (wintypes.HANDLE,)
        self._close.restype = wintypes.BOOL
        self._get_info = kernel.GetFileInformationByHandleEx
        self._set_info = kernel.SetFileInformationByHandle
        for operation in (self._get_info, self._set_info):
            operation.argtypes = (
                wintypes.HANDLE,
                ctypes.c_int,
                wintypes.LPVOID,
                wintypes.DWORD,
            )
            operation.restype = wintypes.BOOL
        self._drive_type = kernel.GetDriveTypeW
        self._drive_type.argtypes = (wintypes.LPCWSTR,)
        self._drive_type.restype = wintypes.UINT
        ntdll = ctypes.WinDLL("ntdll")
        self._nt_create = ntdll.NtCreateFile
        self._nt_create.argtypes = (
            ctypes.POINTER(wintypes.HANDLE),
            wintypes.ULONG,
            ctypes.POINTER(_ObjectAttributes),
            ctypes.POINTER(_IoStatusBlock),
            wintypes.LPVOID,
            wintypes.ULONG,
            wintypes.ULONG,
            wintypes.ULONG,
            wintypes.ULONG,
            wintypes.LPVOID,
            wintypes.ULONG,
        )
        self._nt_create.restype = wintypes.LONG
        self._dos_error = ntdll.RtlNtStatusToDosError
        self._dos_error.argtypes = (wintypes.LONG,)
        self._dos_error.restype = wintypes.ULONG

    def check_root(self, root: Path) -> None:
        """Accept only drive-letter paths backed by a local filesystem."""
        if not re.fullmatch(r"[A-Za-z]:\\", root.anchor) or (
            self._drive_type(root.anchor) not in self._LOCAL_DRIVE_TYPES
        ):
            raise OSError(
                f"Choose a destination on a local Windows drive: {root}"
            )

    @staticmethod
    def check_name(name: str) -> None:
        if (
            not name
            or name.endswith((".", " "))
            or Path(name).is_reserved()
            or any(c in name for c in '\\/:<>"|?*')
        ):
            raise ValueError(f"Unsafe Windows scaffold path component: {name}")

    def pin_directory(
        self, path: Path, parent: int | None, handles: ExitStack
    ) -> int:
        """Deny directory writes and deletion until descendant I/O ends."""
        access = self._READ_ATTRIBUTES | self._LIST_DIRECTORY
        if parent is None:
            handle = self._open_drive(path, access)
        else:
            handle = self._open_child(
                path, parent, access, self._NT_OPEN_IF, self._NT_DIRECTORY
            )
        handles.callback(self._close, handle)
        # FILE_ATTRIBUTE_TAG_INFO contains two DWORDs: attributes and tag.
        info = (wintypes.DWORD * 2)()
        if not self._get_info(
            handle,
            self._FILE_ATTRIBUTE_TAG_INFO,
            ctypes.byref(info),
            ctypes.sizeof(info),
        ):
            raise ctypes.WinError(
                ctypes.get_last_error(), f"Cannot inspect {path}"
            )
        if info[0] & self._ATTRIBUTE_REPARSE_POINT:
            raise OSError(f"Unsafe scaffold directory (reparse point): {path}")
        if not info[0] & self._ATTRIBUTE_DIRECTORY:
            raise OSError(f"Unsafe scaffold directory: {path}")
        return handle

    def create_file(
        self,
        path: Path,
        parent: int,
        handles: ExitStack,
        *,
        delete: bool = False,
        rollback: ExitStack | None = None,
    ) -> int:
        flags = self._NT_NON_DIRECTORY
        if delete:
            flags |= self._NT_DELETE_ON_CLOSE
        handle = wintypes.HANDLE()
        descriptor: int | None = None
        rollback_on_close = True

        def finish():
            if handle.value is None:
                return
            try:
                if rollback_on_close and not delete:
                    self._discard(handle.value)
            finally:
                if descriptor is None:
                    self._close(handle.value)
                else:
                    os.close(descriptor)

        def mark_for_rollback():
            nonlocal rollback_on_close
            rollback_on_close = True

        # Register both actions before NtCreateFile can publish a file. Its
        # out-parameter remains visible to cleanup if the call is interrupted.
        handles.callback(finish)
        if rollback is not None:
            rollback.callback(mark_for_rollback)
        self._open_child(
            path,
            parent,
            self._GENERIC_WRITE | self._DELETE,
            self._NT_CREATE,
            flags,
            handle=handle,
        )
        descriptor = self._msvcrt.open_osfhandle(handle.value, os.O_WRONLY)
        rollback_on_close = False
        return descriptor

    def _open_drive(self, path: Path, access: int) -> int:
        flags = self._BACKUP_SEMANTICS | self._OPEN_REPARSE_POINT
        handle = self._create(
            str(path),
            access,
            self._SHARE_READ,
            None,
            self._OPEN_EXISTING,
            flags,
            None,
        )
        if handle == ctypes.c_void_p(-1).value:
            self._open_error(ctypes.get_last_error(), path)
        return handle

    def _open_child(
        self,
        path: Path,
        parent: int,
        access: int,
        disposition: int,
        flags: int,
        *,
        handle: wintypes.HANDLE | None = None,
    ) -> int:
        # Resolve precisely one name against its pinned parent. Reject reparses
        # in the kernel even if attributes change after a directory was opened.
        name = path.name
        length = len(name.encode("utf-16-le"))
        string = _UnicodeString(length, length + 2, name)
        attributes = _ObjectAttributes(
            ctypes.sizeof(_ObjectAttributes),
            parent,
            ctypes.pointer(string),
            self._OBJ_CASE_INSENSITIVE | self._OBJ_DONT_REPARSE,
            None,
            None,
        )
        status = _IoStatusBlock()
        if handle is None:
            handle = wintypes.HANDLE()
        result = self._nt_create(
            ctypes.byref(handle),
            access | self._SYNCHRONIZE,
            ctypes.byref(attributes),
            ctypes.byref(status),
            None,
            0,
            self._SHARE_READ,
            disposition,
            flags | self._NT_SYNCHRONOUS | self._OPEN_REPARSE_POINT,
            None,
            0,
        )
        if result < 0:
            handle.value = None
            self._open_error(self._dos_error(result), path)
        return handle.value

    @staticmethod
    def _open_error(code: int, path: Path) -> None:
        if code in (80, 183):
            raise FileExistsError(f"Scaffold path already exists: {path}")
        if code == 4395:  # ERROR_REPARSE_POINT_ENCOUNTERED
            raise OSError(f"Unsafe scaffold path (reparse point): {path}")
        reason = ctypes.FormatError(code).strip()
        raise ctypes.WinError(code, f"Cannot safely open {path}: {reason}")

    def _discard(self, handle: int) -> None:
        # FILE_DISPOSITION_INFO.DeleteFile is a one-byte Win32 BOOLEAN.
        delete = wintypes.BOOLEAN(True)
        if not self._set_info(
            handle,
            self._FILE_DISPOSITION_INFO,
            ctypes.byref(delete),
            ctypes.sizeof(delete),
        ):
            raise ctypes.WinError(ctypes.get_last_error())


def _check_duplicates(files: tuple[tuple[Path, str], ...]) -> None:
    if len({path for path, _ in files}) != len(files):
        raise ValueError("A grouped file write cannot contain duplicate paths")


def _file_snapshot(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def _temporary(directory: int, cleanup: _Cleanup) -> tuple[Path, int]:
    name = Path(f".qgsmith-{uuid4().hex}")
    descriptor = os.open(
        name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory
    )
    cleanup(_unlink_if_present, name, directory)
    return name, descriptor


def _unlink_if_present(name: Path, directory: int | None = None) -> None:
    if _WINDOWS:
        try:
            info = name.lstat()
        except FileNotFoundError:
            return
        if (
            stat.S_ISREG(info.st_mode)
            and not is_redirecting_entry(info)
            and not info.st_mode & stat.S_IWRITE
        ):
            os.chmod(name, info.st_mode | stat.S_IWRITE)
    try:
        os.unlink(name, dir_fd=directory)
    except FileNotFoundError:
        pass


@contextmanager
def _staging() -> Iterator[_Cleanup]:
    errors = []

    def run(callback, *args):
        try:
            callback(*args)
        except OSError as error:
            errors.append(str(error))

    try:
        with ExitStack() as stack:
            yield lambda callback, *args: stack.callback(run, callback, *args)
    except BaseException as error:
        if errors:
            details = "; ".join(errors)
            if isinstance(error, Exception):
                raise OSError(
                    f"{error}; staging cleanup failed: {details}"
                ) from error
            raise error from OSError(f"Staging cleanup failed: {details}")
        raise
    if errors:
        raise OSError(f"Staging cleanup failed: {'; '.join(errors)}")


def _publish(
    prepared: list[_PreparedWrite], verify: Callable[[], None] | None = None
) -> None:
    attempted: list[_PreparedWrite] = []
    if verify is not None:
        verify()
    try:
        for write in prepared:
            attempted.append(write)
            write.publish()
            if verify is not None:
                verify()
    except BaseException as error:
        failures = _rollback(attempted)
        if failures:
            reason = str(error) or type(error).__name__
            raise OSError(
                f"{reason}; rollback incomplete: {'; '.join(failures)}"
            ) from error
        raise


def _rollback(attempted: list[_PreparedWrite]) -> list[str]:
    failures = []
    for write in reversed(attempted):
        try:
            write.restore()
        except (OSError, KeyboardInterrupt) as error:
            failures.append(write.rollback_failure(error))
    return failures


def is_redirecting_entry(info: os.stat_result) -> bool:
    """Detect symlinks and Windows reparse points, including junctions."""
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0)
        & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )
