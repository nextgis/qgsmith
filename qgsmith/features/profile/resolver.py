# SPDX-License-Identifier: GPL-2.0-or-later

"""Resolve QGIS profile directories for each supported distribution."""

import configparser
import os
import platform
import shutil
import stat
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from qgsmith.features.profile.probe import (
    ProfileKind,
    QgisProfile,
)
from qgsmith.features.qgis.distribution import QgisDistribution
from qgsmith.infrastructure.filesystem.text import is_redirecting_entry

_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    "CONIN$",
    "CONOUT$",
    *(
        f"{port}{number}"
        for port in ("COM", "LPT")
        for number in "123456789¹²³"
    ),
}
_CAN_PIN_DIRECTORIES = (
    hasattr(os, "O_DIRECTORY")
    and hasattr(os, "O_NOFOLLOW")
    and {os.open, os.mkdir} <= os.supports_dir_fd
)


class ProfileError(RuntimeError):
    """Raised when a QGIS profile directory cannot be resolved."""


class ProfileNameError(ValueError):
    """The supplied name does not identify a portable profile directory."""


class ProfileDeletionError(OSError):
    """Recursive deletion started and may have removed some profile data."""

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(f"{reason}; inspect {path}")
        self.path = path


@dataclass(frozen=True)
class ProfileCatalog:
    """Resolve existing profiles for a runtime and an optional project.

    Pass the runtime's user root and the selected project root independently.
    A missing root makes that kind unavailable. Resolution never writes files.
    Pass ``user_profiles`` to reuse a runtime probe's profile paths and names.
    """

    user_root: Path | None = None
    project_root: Path | None = None
    user_profiles: tuple[QgisProfile, ...] | None = None

    def root(self, kind: ProfileKind) -> Path:
        """Return the containing directory, whether or not it exists."""
        if kind is ProfileKind.USER:
            if self.user_root is None:
                raise ProfileError("A QGIS runtime is required for --user")
            return self.user_root
        if self.project_root is None:
            raise ProfileError("Select a plugin project to use --isolated")
        return self.project_root / ".qgsmith" / "profiles"

    def list(self, kind: ProfileKind | None = None) -> tuple[QgisProfile, ...]:
        """List available profiles in user, then isolated, name order."""
        kinds = (kind,) if kind is not None else self._available_kinds()
        return tuple(
            profile for scope in kinds for profile in self._profiles(scope)
        )

    def resolve(
        self,
        name: str | None = None,
        kind: ProfileKind | None = None,
        *,
        saved: QgisProfile | None = None,
    ) -> QgisProfile:
        """Select an existing profile without persisting an override.

        Reuse a saved identity when both selectors are omitted or the kind
        and any supplied name match it. Without a name or applicable saved
        identity require ``default`` in the requested kind (user by default).
        A name alone must uniquely identify a profile across both kinds.
        """
        if saved is not None and (name is None or name == saved.name):
            if (name is None and kind is None) or kind is saved.kind:
                return self.check(saved)
        if name is None:
            name, kind = "default", kind or ProfileKind.USER
        self.validate_name(name)
        scopes = (kind,) if kind is not None else self._available_kinds()
        matches = tuple(
            profile
            for scope in scopes
            if (profile := self._find(name, scope)) is not None
        )
        if len(matches) > 1:
            raise ProfileError(
                f"QGIS profile '{name}' exists in both scopes; "
                "specify --user or --isolated"
            )
        if matches:
            return self.check(matches[0])
        if name == "default":
            raise ProfileError(
                "No default QGIS profile found; list profiles with "
                "`qgsmith profile list`, then select or create one"
            )
        raise ProfileError(
            f"QGIS profile '{name}' not found; run `qgsmith profile list`"
        )

    def check(self, profile: QgisProfile) -> QgisProfile:
        """Require an existing profile and a safe, confined plugin path."""
        self.validate_name(profile.name)
        root = self.root(profile.kind)
        directory = profile.directory
        plugins = profile.plugins_directory
        if directory != root / profile.name:
            raise ProfileError(f"Invalid QGIS profile path: {directory}")
        self.check_path(directory, allow_missing=False)
        if plugins == directory or not plugins.is_relative_to(directory):
            raise ProfileError(
                f"Plugin directory is outside the QGIS profile: {plugins}"
            )
        self.check_path(plugins)
        boundary = (
            self.project_root
            if profile.kind is ProfileKind.ISOLATED
            else root.parent
        )
        _check_mounts_between(boundary, plugins)
        return profile

    @staticmethod
    def check_path(path: Path, *, allow_missing: bool = True) -> None:
        """Reject non-directories and redirects, including dangling links."""
        _check_directory_chain(path, allow_missing=allow_missing)

    def create(
        self, name: str, kind: ProfileKind = ProfileKind.USER
    ) -> QgisProfile:
        """Create an empty profile directory; QGIS initializes it on use."""
        self.validate_name(name)
        root = self.root(kind)
        _check_directory_chain(root, allow_missing=True)
        path = root / name
        if kind is ProfileKind.ISOLATED:
            _check_mounts_between(self.project_root, path)
        try:
            if _CAN_PIN_DIRECTORIES:
                with _open_directory(root, create=True) as root_fd:
                    os.mkdir(name, mode=0o700, dir_fd=root_fd)
            else:
                root.mkdir(parents=True, exist_ok=True)
                _check_directory_chain(root)
                path.mkdir(mode=0o700)
        except FileExistsError as error:
            raise ProfileError(f"Profile already exists: {path}") from error
        return self._profile(path, kind)

    def plan_removal(self, profile: QgisProfile) -> "ProfileRemoval":
        """Check confinement and bind approval to the existing directory."""
        self.validate_name(profile.name)
        root = self.root(profile.kind)
        if profile.directory != root / profile.name:
            raise ProfileError(
                f"Profile is outside its root: {profile.directory}"
            )
        _check_directory_chain(profile.directory)
        boundary = (
            self.project_root
            if profile.kind is ProfileKind.ISOLATED
            else root.parent
        )
        _check_mounts_between(boundary, root)
        _check_mounts(profile.directory)
        return ProfileRemoval(
            profile, root.lstat(), profile.directory.lstat(), boundary
        )

    @staticmethod
    def validate_name(name: str) -> None:
        """Reject separators, reserved names and aliases in profile names."""
        if (
            not name
            or name.startswith(".")
            or name != name.strip()
            or name.endswith(".")
            or any(char in '/\\<>:"|?*' or ord(char) < 32 for char in name)
            or "\x7f" in name
            or name.partition(".")[0].rstrip().upper() in _RESERVED_NAMES
            or name.casefold() == "profiles.ini"
        ):
            raise ProfileNameError(
                "Expected a single, valid QGIS profile name"
            )

    def _available_kinds(self) -> tuple[ProfileKind, ...]:
        return tuple(
            kind
            for kind, root in (
                (ProfileKind.USER, self.user_root),
                (ProfileKind.ISOLATED, self.project_root),
            )
            if root is not None
        )

    def _profiles(self, kind: ProfileKind) -> tuple[QgisProfile, ...]:
        root = self.root(kind)
        if kind is ProfileKind.USER and self.user_profiles is not None:
            return tuple(sorted(self.user_profiles, key=lambda p: p.name))
        if kind is ProfileKind.ISOLATED:
            _check_directory_chain(root, allow_missing=True)
            _check_mounts_between(self.project_root, root)
        if not root.is_dir():
            return ()
        return tuple(
            self._profile(path, kind)
            for path in sorted(root.iterdir())
            if not path.name.startswith(".")
            and path.is_dir()
            and (
                kind is ProfileKind.USER
                or not is_redirecting_entry(path.lstat())
            )
        )

    def _find(self, name: str, kind: ProfileKind) -> QgisProfile | None:
        root = self.root(kind)
        if kind is ProfileKind.USER and self.user_profiles is not None:
            return next(
                (p for p in self.user_profiles if p.name == name),
                None,
            )
        path = root / name
        self.check_path(path)
        if not path.is_dir():
            return None
        # QGIS compares profile names exactly, even on a case-insensitive FS.
        return next(
            (
                self._profile(entry, kind)
                for entry in path.parent.iterdir()
                if entry.name == name
            ),
            None,
        )

    @staticmethod
    def _profile(path: Path, kind: ProfileKind) -> QgisProfile:
        return QgisProfile(
            path.name, path, path / "python" / "plugins", kind, path.parent
        )


@dataclass(frozen=True)
class ProfileRemoval:
    """Keep the identity of the profile covered by a removal confirmation."""

    profile: QgisProfile
    _root_info: os.stat_result
    _profile_info: os.stat_result
    _mount_boundary: Path | None

    def apply(self) -> None:
        """Delete only the approved tree, without following profile links.

        :raises ProfileError: If the directory changed or contains mounts.
        :raises ProfileDeletionError: If a recursive deletion fails and the
            profile could be partially removed. Inspect it before retrying.
        """
        path = self.profile.directory
        try:
            _check_directory_chain(path)
            _check_mounts_between(self._mount_boundary, path.parent)
            _check_mounts(path)
        except OSError as error:
            raise ProfileError(
                f"Could not recheck profile {path}: {error}"
            ) from error
        if shutil.rmtree.avoids_symlink_attacks and _CAN_PIN_DIRECTORIES:
            self._apply_with_descriptor(path)
        else:
            raise ProfileError(
                "Safe profile removal is unavailable on this system"
            )

    def _apply_with_descriptor(self, path: Path) -> None:
        with _open_directory(path.parent) as root_fd:
            self._verify(os.fstat(root_fd), _relative_stat(root_fd, path))
            quarantine = path.parent / f".qgsmith-removal-{uuid4().hex}"
            os.mkdir(quarantine.name, mode=0o700, dir_fd=root_fd)
            try:
                self._remove_quarantined(path, root_fd, quarantine)
            except KeyboardInterrupt as error:
                raise ProfileDeletionError(
                    path, "Removal interrupted"
                ) from error
            finally:
                try:
                    os.rmdir(quarantine.name, dir_fd=root_fd)
                except OSError:
                    # Preserve the quarantined tree and any recovery path.
                    pass

    def _remove_quarantined(
        self, path: Path, root_fd: int, quarantine: Path
    ) -> None:
        if sys.version_info < (3, 11) and platform.system() != "Linux":
            raise ProfileError(
                "Safe profile removal requires Python 3.11 on this system"
            )
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        quarantine_fd = os.open(quarantine.name, flags, dir_fd=root_fd)
        retained = quarantine / path.name
        try:
            os.rename(
                path.name,
                path.name,
                src_dir_fd=root_fd,
                dst_dir_fd=quarantine_fd,
            )
            moved = _relative_stat(quarantine_fd, retained)
            # rename changes ctime; compare identity rather than timestamps.
            if not os.path.samestat(
                moved, self._profile_info
            ) or is_redirecting_entry(moved):
                raise ProfileDeletionError(
                    retained,
                    "Profile was replaced before removal; "
                    "preserved the replacement",
                )
            _check_mounts(retained)
            if sys.version_info >= (3, 11):
                shutil.rmtree(path.name, dir_fd=quarantine_fd)
            else:
                shutil.rmtree(
                    Path("/proc/self/fd") / str(quarantine_fd) / path.name
                )
        except (OSError, ProfileError, KeyboardInterrupt) as error:
            if isinstance(error, ProfileDeletionError):
                raise
            recovery = (
                retained if _entry_exists(quarantine_fd, path.name) else path
            )
            reason = (
                "Removal interrupted"
                if isinstance(error, KeyboardInterrupt)
                else str(error)
            )
            raise ProfileDeletionError(recovery, reason) from error
        finally:
            os.close(quarantine_fd)

    def _verify(self, root: os.stat_result, profile: os.stat_result) -> None:
        if (
            not os.path.samestat(root, self._root_info)
            or not os.path.samestat(profile, self._profile_info)
            or is_redirecting_entry(profile)
            or profile.st_ctime_ns != self._profile_info.st_ctime_ns
        ):
            raise ProfileError(
                "Profile changed during confirmation; try again"
            )


@dataclass(frozen=True)
class ProfileResolver:
    """Locate the ``profiles`` directory for a QGIS distribution.

    QGIS stores per-profile data under ``<profiles>/<profile>/`` where
    ``<profiles>`` depends on the distribution, the OS and (for Flatpak)
    on the sandbox data directory. The resolver only inspects the
    filesystem; it never creates or modifies anything.
    """

    system: str | None = None
    home: Path | None = None
    appdata: Path | None = None

    def profiles_directory(self, distribution: QgisDistribution) -> Path:
        """Return the directory that contains one subdirectory per profile."""
        system = self.system or platform.system()
        home = self.home or Path.home()
        relative = self._relative_profiles_path(distribution, system, home)
        if system == "Windows":
            appdata = self.appdata or Path(
                os.environ.get("APPDATA", str(home / "AppData" / "Roaming"))
            )
            return appdata / relative
        if system == "Darwin":
            return home / "Library" / "Application Support" / relative
        return home / relative

    def resolve(
        self,
        distribution: QgisDistribution,
        profile: str | None = None,
        *,
        kind: ProfileKind | None = None,
        project_root: Path | None = None,
        choose: Callable[[tuple[str, ...], str | None], str | None]
        | None = None,
    ) -> Path:
        """Resolve an explicit or unambiguous profile.

        With an explicit kind or project root, use the same scope and default
        rules as :class:`ProfileCatalog`. Without either, the optional user
        profile picker receives the configured default as a hint. None cancels.
        """
        catalog = ProfileCatalog(
            self.profiles_directory(distribution)
            if kind is not ProfileKind.ISOLATED
            else None,
            project_root,
        )
        if profile is not None or kind is not None or project_root is not None:
            return catalog.resolve(profile, kind).directory
        profiles_path = catalog.root(ProfileKind.USER)
        if not profiles_path.is_dir():
            raise ProfileError(
                f"QGIS profiles directory not found: {profiles_path}"
            )
        profiles = tuple(
            sorted(
                path.name for path in profiles_path.iterdir() if path.is_dir()
            )
        )
        if not profiles:
            raise ProfileError(f"No QGIS profiles found in {profiles_path}")
        if len(profiles) == 1:
            return profiles_path / profiles[0]
        default = self._default_profile(profiles_path)
        if choose is None:
            available = ", ".join(profiles)
            hint = f" (default is '{default}')" if default in profiles else ""
            raise ProfileError(
                "Multiple QGIS profiles found; pass --profile with one of: "
                f"{available}{hint}"
            )
        selected = choose(profiles, default if default in profiles else None)
        if selected is None:
            raise ProfileError("Profile selection cancelled")
        if selected not in profiles:
            raise ProfileError("Choose one of the listed QGIS profiles")
        return self._existing_profile(profiles_path, selected)

    @staticmethod
    def _relative_profiles_path(
        distribution: QgisDistribution, system: str, home: Path
    ) -> Path:
        if distribution in (
            QgisDistribution.VANILLA,
            QgisDistribution.VANILLA_FLATPAK,
        ):
            qgis_root = Path("QGIS") / "QGIS4" / "profiles"
        elif distribution in (
            QgisDistribution.NEXTGIS,
            QgisDistribution.NEXTGIS_FLATPAK,
        ):
            qgis_root = Path("NextGIS") / "ngqgis" / "profiles"
        else:
            raise ProfileError(f"Unknown QGIS distribution: {distribution}")
        if distribution is QgisDistribution.VANILLA_FLATPAK:
            return Path(".var/app/org.qgis.qgis/data") / qgis_root
        if distribution is QgisDistribution.NEXTGIS_FLATPAK:
            return Path(".var/app/com.nextgis.ngqgis/data") / qgis_root
        return qgis_root

    @staticmethod
    def _existing_profile(profiles_path: Path, profile: str) -> Path:
        return ProfileCatalog(profiles_path).resolve(profile).directory

    @staticmethod
    def _default_profile(profiles_path: Path) -> str | None:
        ini_path = profiles_path / "profiles.ini"
        if not ini_path.is_file():
            return None
        parser = configparser.ConfigParser()
        parser.read(ini_path)
        return parser.get("core", "defaultProfile", fallback=None)


def _check_directory_chain(path: Path, *, allow_missing: bool = False) -> None:
    if not path.is_absolute() or ".." in path.parts:
        raise ProfileError(f"Unsafe QGIS profile path: {path}")
    for parent in (*reversed(path.parents), path):
        try:
            info = parent.lstat()
        except FileNotFoundError as error:
            if allow_missing:
                return
            raise ProfileError(
                f"QGIS profile directory not found: {parent}"
            ) from error
        if not stat.S_ISDIR(info.st_mode) or is_redirecting_entry(info):
            raise ProfileError(f"Unsafe QGIS profile path: {parent}")


def _check_mounts(path: Path) -> None:
    mounts = _linux_mount_points()
    for directory, children, _ in os.walk(path, onerror=_raise_walk_error):
        location = Path(directory)
        if location in mounts or location.is_mount():
            raise ProfileError(f"Profile contains a mount point: {location}")
        children[:] = [
            name
            for name in children
            if not is_redirecting_entry((location / name).lstat())
        ]


def _check_mounts_between(project_root: Path | None, path: Path) -> None:
    mounts = _linux_mount_points()
    for location in (path, *path.parents):
        if location == project_root:
            return
        if location in mounts or location.is_mount():
            raise ProfileError(f"Profile crosses a mount point: {location}")


def _linux_mount_points() -> set[Path]:
    # is_mount() cannot distinguish same-filesystem bind mounts on Linux.
    if platform.system() != "Linux":
        return set()
    with Path("/proc/self/mountinfo").open(
        encoding="utf-8", errors="surrogateescape"
    ) as stream:
        return {_mount_point(line.split()[4]) for line in stream}


def _mount_point(value: str) -> Path:
    return Path(
        value.replace(r"\040", " ")
        .replace(r"\011", "\t")
        .replace(r"\012", "\n")
        .replace(r"\134", "\\")
    )


def _raise_walk_error(error: OSError) -> None:
    raise error


def _relative_stat(directory: int, path: Path) -> os.stat_result:
    try:
        return os.stat(path.name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError as error:
        raise ProfileError(
            f"Profile vanished during confirmation: {path}"
        ) from error


def _entry_exists(directory: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


@contextmanager
def _open_directory(path: Path, *, create: bool = False) -> Iterator[int]:
    """Pin each path component without traversing symlinks on POSIX."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(path.anchor, flags)
    try:
        for component in path.parts[1:]:
            if create:
                _make_directory(component, descriptor)
            child = os.open(component, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        yield descriptor
    finally:
        os.close(descriptor)


def _make_directory(name: str, parent: int) -> None:
    try:
        os.mkdir(name, dir_fd=parent)
    except FileExistsError:
        pass
