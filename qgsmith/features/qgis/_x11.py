# SPDX-License-Identifier: GPL-2.0-or-later

"""Send the same close request as the window manager, via local X11."""

import os
import socket
import struct
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from ctypes import (
    CDLL,
    POINTER,
    Structure,
    byref,
    c_char_p,
    c_int,
    c_uint8,
    c_uint16,
    c_uint32,
    c_void_p,
    string_at,
)
from functools import lru_cache


class X11Error(RuntimeError):
    """Report an unavailable desktop or a rejected window request."""


class _ScreenIterator(Structure):
    _fields_ = [
        ("root", POINTER(c_uint32)),
        ("remaining", c_int),
        ("index", c_int),
    ]


def _bind(library: CDLL, name: str, result: object, *arguments: object):
    function = getattr(library, f"xcb_{name}")
    function.restype = result
    function.argtypes = arguments
    return function


class _Xcb:
    def __init__(self) -> None:
        core = CDLL("libxcb.so.1")
        resources = CDLL("libxcb-res.so.0")
        libc = CDLL(None)
        ptr = c_void_p
        word = c_uint32
        self.free = libc.free
        self.free.argtypes = (ptr,)
        self.free.restype = None
        self.connect = _bind(core, "connect", ptr, c_char_p, POINTER(c_int))
        self.disconnect = _bind(core, "disconnect", None, ptr)
        self.connection_error = _bind(core, "connection_has_error", c_int, ptr)
        self.socket = _bind(core, "get_file_descriptor", c_int, ptr)
        self.setup = _bind(core, "get_setup", ptr, ptr)
        self.roots = _bind(core, "setup_roots_iterator", _ScreenIterator, ptr)
        self.next_screen = _bind(
            core, "screen_next", None, POINTER(_ScreenIterator)
        )
        self.intern = _bind(
            core, "intern_atom", word, ptr, c_uint8, c_uint16, c_char_p
        )
        self.intern_reply = _bind(
            core, "intern_atom_reply", ptr, ptr, word, ptr
        )
        self.property = _bind(
            core,
            "get_property",
            word,
            ptr,
            c_uint8,
            word,
            word,
            word,
            word,
            word,
        )
        self.property_reply = _bind(
            core, "get_property_reply", ptr, ptr, word, ptr
        )
        self.client_ids = _bind(
            resources, "res_query_client_ids", word, ptr, word, POINTER(word)
        )
        self.client_ids_reply = _bind(
            resources, "res_query_client_ids_reply", ptr, ptr, word, ptr
        )
        self.grab = _bind(core, "grab_server_checked", word, ptr)
        self.ungrab = _bind(core, "ungrab_server", word, ptr)
        self.send = _bind(
            core,
            "send_event_checked",
            word,
            ptr,
            c_uint8,
            word,
            word,
            c_char_p,
        )
        self.check = _bind(core, "request_check", ptr, ptr, word)


@lru_cache(maxsize=1)
def _xcb() -> _Xcb:
    return _Xcb()


class X11Desktop:
    """Identify and request closure of windows on the current local display."""

    def __init__(self, xcb: _Xcb, connection: int, root: int) -> None:
        self._xcb = xcb
        self._connection = connection
        self._root = root
        self._atoms: dict[bytes, int] = {}

    @classmethod
    @contextmanager
    def connect(cls) -> Iterator["X11Desktop"]:
        """Open an X11 connection with peer PIDs in our own PID namespace."""
        display = os.environ.get("DISPLAY", "")
        if not display.startswith((":", "unix:")):
            raise X11Error("No local X11 display; close QGIS in its window.")
        try:
            xcb = _xcb()
        except OSError as error:
            raise X11Error(
                "X11 or XRes is unavailable; close QGIS in its window."
            ) from error

        screen_index = c_int()
        connection = xcb.connect(os.fsencode(display), byref(screen_index))
        try:
            if xcb.connection_error(connection):
                raise X11Error(
                    "Cannot connect to X11; close QGIS in its window."
                )
            cls._verify_peer(xcb.socket(connection))
            roots = xcb.roots(xcb.setup(connection))
            for _ in range(screen_index.value):
                xcb.next_screen(byref(roots))
            yield cls(xcb, connection, roots.root[0])
        finally:
            xcb.disconnect(connection)

    def titles(self, pids: set[int]) -> dict[int, str]:
        """Return titles only for PIDs with an unambiguous main window."""
        titles: dict[int, str] = {}
        for pid, windows in self._windows(pids).items():
            if len(windows) != 1:
                continue
            data = self._property(
                windows[0], b"_NET_WM_NAME", b"UTF8_STRING", 8
            )
            if data is not None:
                titles[pid] = data.decode("utf-8", errors="replace")
        return titles

    def request_close(
        self, pid: int, verify_process: Callable[[], None]
    ) -> None:
        """Send WM_DELETE_WINDOW once, to a server-verified local client."""
        connection = self._connection
        # Freeze window ownership during validation and delivery. Never trust
        # a client-set _NET_WM_PID or an XID from a previous snapshot.
        self._check(self._xcb.grab(connection))
        try:
            windows = self._windows({pid}).get(pid, [])
            if len(windows) != 1:
                raise X11Error(
                    "No unambiguous X11 main window. Close QGIS in its window."
                )
            window = windows[0]
            delete = self._atom(b"WM_DELETE_WINDOW")
            protocols = self._property(window, b"WM_PROTOCOLS", b"ATOM", 32)
            if delete == 0 or delete not in _words(protocols):
                raise X11Error(
                    "The window does not support a normal close request."
                )
            verify_process()
            event = struct.pack(
                "=BBH7I",
                33,
                32,
                0,
                window,
                self._atom(b"WM_PROTOCOLS"),
                delete,
                0,
                0,
                0,
                0,
            )
            self._check(self._xcb.send(connection, 0, window, 0, event))
        finally:
            # The connection owns the grab; disconnect releases it even if
            # the ungrab request itself is interrupted.
            self._xcb.ungrab(connection)

    @staticmethod
    def _verify_peer(fd: int) -> None:
        try:
            with socket.socket(fileno=os.dup(fd)) as peer:
                if peer.family != socket.AF_UNIX:
                    raise OSError("X11 socket is not local")
                credentials = peer.getsockopt(
                    socket.SOL_SOCKET, socket.SO_PEERCRED, 12
                )
            pid, _, _ = struct.unpack("=iii", credentials)
            if os.readlink(f"/proc/{pid}/ns/pid") == os.readlink(
                "/proc/self/ns/pid"
            ):
                return
        except OSError:
            pass
        raise X11Error("Cannot verify local X11 window ownership.")

    def _windows(self, pids: set[int]) -> dict[int, list[int]]:
        if not pids:
            return {}
        clients = self._property(
            self._root, b"_NET_CLIENT_LIST", b"WINDOW", 32
        )
        windows: dict[int, list[int]] = {}
        for window in _words(clients):
            pid = self._owner(window)
            if pid in pids and self._is_main_window(window):
                windows.setdefault(pid, []).append(window)
        return windows

    def _is_main_window(self, window: int) -> bool:
        if (
            self._property(window, b"WM_TRANSIENT_FOR", b"WINDOW", 32)
            is not None
        ):
            return False
        # QGIS Desktop advertises NORMAL on its main window. Qt can include
        # NORMAL as a fallback on splash screens and other auxiliary windows.
        kinds = self._property(window, b"_NET_WM_WINDOW_TYPE", b"ATOM", 32)
        return _words(kinds) == (self._atom(b"_NET_WM_WINDOW_TYPE_NORMAL"),)

    def _owner(self, window: int) -> int:
        # XRes 1.2 returns the server's view of the local client's PID.
        request = (c_uint32 * 2)(window, 2)
        cookie = self._xcb.client_ids(self._connection, 1, request)
        reply = self._xcb.client_ids_reply(self._connection, cookie, None)
        if not reply:
            return 0
        try:
            length, count = struct.unpack("=II", string_at(reply + 4, 8))
            if count == 1 and length == 4:
                _, mask, size, pid = struct.unpack(
                    "=4I", string_at(reply + 32, 16)
                )
                if mask == 2 and size == 4:
                    return pid
            return 0
        finally:
            self._xcb.free(reply)

    def _atom(self, name: bytes) -> int:
        if name not in self._atoms:
            cookie = self._xcb.intern(self._connection, 1, len(name), name)
            reply = self._xcb.intern_reply(self._connection, cookie, None)
            if not reply:
                raise X11Error("Lost the X11 connection.")
            try:
                self._atoms[name] = c_uint32.from_address(reply + 8).value
            finally:
                self._xcb.free(reply)
        return self._atoms[name]

    def _property(
        self, window: int, name: bytes, kind: bytes, fmt: int
    ) -> bytes | None:
        atom = self._atom(name)
        if not atom:
            return None
        type_atom = self._atom(kind)
        if not type_atom:
            raise X11Error("Could not resolve the expected X11 property type.")
        cookie = self._xcb.property(
            self._connection, 0, window, atom, type_atom, 0, 16384
        )
        reply = self._xcb.property_reply(self._connection, cookie, None)
        if not reply:
            raise X11Error(f"Could not read X11 property {name.decode()}.")
        try:
            length, actual_type, remaining, size = struct.unpack(
                "=4I", string_at(reply + 4, 16)
            )
            if not actual_type:
                return None
            count = size * (fmt // 8)
            if (
                actual_type != type_atom
                or c_uint8.from_address(reply + 1).value != fmt
                or remaining
                or count > length * 4
            ):
                raise X11Error(f"Unexpected X11 property {name.decode()}.")
            return string_at(reply + 32, count)
        finally:
            self._xcb.free(reply)

    def _check(self, cookie: int) -> None:
        error = self._xcb.check(self._connection, cookie)
        if error:
            self._xcb.free(error)
        if error or self._xcb.connection_error(self._connection):
            raise X11Error(
                "X11 did not confirm the close request. Check the QGIS window."
            )


def _words(data: bytes | None) -> tuple[int, ...]:
    return struct.unpack(f"={len(data) // 4}I", data) if data else ()
