# SPDX-License-Identifier: GPL-2.0-or-later

import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from qgsmith.features.resources.compiler import is_declared_qrc_input
from qgsmith.infrastructure.filesystem.locking import file_lock

from .artifact_receipt import ArtifactReceipt, file_identity, regular_file
from .build_state import BuildState, FileIdentity
from .configuration import ConfigurationCache, ConfigurationError
from .context import ProjectContext, ProjectLocator
from .editable_targets import EditableTargets
from .paths import matches, relative_path

_PROTECTED_PARTS = {
    ".git",
    ".venv",
    "venv",
    ".tox",
    ".nox",
    "__pycache__",
    "profiles",
    ".vscode",
    ".idea",
}
_PROTECTED_FILES = {
    "pyproject.toml",
    "pyvenv.cfg",
    "profiles.ini",
    ".gitignore",
    ".qgsmith-install.json",
    ".qgsmith-runtime.json",
}
_PATH_SETTINGS = {"file", "readme", "source", "icon"}
_LINK_SCAN_EXCLUDED = {".git", ".venv", "venv", "__pycache__"}


@dataclass(frozen=True)
class CleanEntry:
    """Describe a file or directory reported in the plan or result."""

    scope: str
    path: Path
    reason: str


@dataclass(frozen=True)
class CleanPlan:
    """Describe the exact file identities approved by a clean invocation."""

    _candidates: tuple["_Candidate", ...]
    skipped: tuple[CleanEntry, ...]

    @property
    def files(self) -> tuple[CleanEntry, ...]:
        return tuple(candidate.entry for candidate in self._candidates)


@dataclass(frozen=True)
class CleanResult:
    """Report completed, skipped and failed removals separately."""

    removed: tuple[CleanEntry, ...]
    skipped: tuple[CleanEntry, ...]
    failed: tuple[CleanEntry, ...]


class ProjectCleaner:
    """Remove individually verified outputs from the configured project.

    Leave directories, locks and receipts in place. In particular, a build
    receipt must survive a partial clean for the next build to manage the
    remaining files. Never recover an interrupted build as a side effect.
    """

    def __init__(
        self,
        project: ProjectContext,
        *,
        dist: bool = False,
        cache: bool = False,
        build_output: Path | None = None,
    ):
        self._project = project
        self._build = BuildState(
            project.root,
            build_output or project.output_directory("build", "build"),
            project.package_name,
        )
        self._dist = (
            ArtifactReceipt(
                project.root,
                project.output_directory("package", "dist"),
                project.package_name,
            )
            if dist
            else None
        )
        self._cache = cache

    def clean_build_locked(self, inputs: set[Path]) -> CleanResult:
        """Clean the selected build under both required locks."""
        area = next(self._areas())
        protection = _ProtectedPaths(
            self._project, build_root=area.root, inputs=inputs
        )
        candidates: dict[Path, _Candidate] = {}
        skipped: list[CleanEntry] = []
        self._inspect(area, protection, candidates, skipped)
        removed: list[CleanEntry] = []
        failed: list[CleanEntry] = []
        for candidate in candidates.values():
            self._remove(candidate, removed, skipped, failed)
        return CleanResult(tuple(removed), tuple(skipped), tuple(failed))

    def plan(self) -> CleanPlan:
        """Inspect selected scopes without creating locks or other files."""
        protection = _ProtectedPaths(self._project)
        candidates: dict[Path, _Candidate] = {}
        skipped: list[CleanEntry] = []
        for area in self._areas():
            try:
                self._inspect(area, protection, candidates, skipped)
            except (OSError, RuntimeError, ValueError) as error:
                skipped.append(
                    CleanEntry(area.scope, area.location, str(error))
                )
        if self._cache:
            skipped.append(
                CleanEntry(
                    "cache",
                    self._project.root / ".qgsmith/cache",
                    "No verified build cache outputs",
                )
            )
        return CleanPlan(tuple(candidates.values()), tuple(skipped))

    def apply(self, plan: CleanPlan) -> CleanResult:
        """Revalidate approved paths under their publication locks and unlink.

        A changed receipt, new protection, or changed file no longer counts
        as approval. Continue across independent files after a write failure.
        """
        if not plan.files:
            return CleanResult((), plan.skipped, ())
        with EditableTargets(self._project.root).locked():
            return self._apply(plan)

    def _apply(self, plan: CleanPlan) -> CleanResult:
        project = ProjectLocator().at(self._project.root)
        if project != self._project:
            return CleanResult(
                (),
                plan.skipped
                + tuple(
                    CleanEntry(
                        entry.scope,
                        entry.path,
                        "Project configuration changed",
                    )
                    for entry in plan.files
                ),
                (),
            )
        protection = _ProtectedPaths(project)
        approved: dict[Path, list[_Candidate]] = {}
        skipped = list(plan.skipped)
        removed = []
        failed = []
        for candidate in plan._candidates:
            approved.setdefault(candidate.lock, []).append(candidate)
        for lock, entries in approved.items():
            result = self._apply_locked(lock, entries, protection)
            removed.extend(result.removed)
            skipped.extend(result.skipped)
            failed.extend(result.failed)
        return CleanResult(tuple(removed), tuple(skipped), tuple(failed))

    def _areas(self) -> Iterator["_Area"]:
        state = self._build
        yield _Area(
            "build",
            state.root,
            state.root / state.package,
            state.receipt.with_suffix(".lock"),
            state.read_receipt,
            state.receipt,
            state.pending,
        )
        if (receipt := self._dist) is not None:
            yield _Area(
                "dist",
                receipt.root,
                receipt.root,
                receipt.lock_path,
                receipt.read,
                None,
                None,
                receipt,
            )

    def _apply_locked(
        self,
        lock: Path,
        entries: list["_Candidate"],
        protection: "_ProtectedPaths",
    ) -> CleanResult:
        removed: list[CleanEntry] = []
        skipped: list[CleanEntry] = []
        failed: list[CleanEntry] = []
        fresh: dict[Path, _Candidate] = {}
        changed: list[CleanEntry] = []
        try:
            regular_file(lock)
            with file_lock(lock, existing_only=True):
                for area in self._areas():
                    if area.lock == lock:
                        self._inspect(area, protection, fresh, changed)
                reasons = {entry.path: entry.reason for entry in changed}
                for candidate in entries:
                    entry = candidate.entry
                    if fresh.get(entry.path) == candidate:
                        self._remove(candidate, removed, skipped, failed)
                        continue
                    reason = reasons.get(entry.path, "Ownership changed")
                    skipped.append(CleanEntry(entry.scope, entry.path, reason))
        except (OSError, RuntimeError, ValueError) as error:
            failed.extend(
                CleanEntry(c.entry.scope, c.entry.path, str(error))
                for c in entries
            )
        return CleanResult(tuple(removed), tuple(skipped), tuple(failed))

    @staticmethod
    def _inspect(
        area: "_Area",
        protection: "_ProtectedPaths",
        candidates: dict[Path, "_Candidate"],
        skipped: list[CleanEntry],
    ) -> None:
        if not area.location.exists() and not area.location.is_symlink():
            return
        safety = protection.reason(area.location, directory=True)
        if safety:
            raise ValueError(safety)
        if area.pending is not None and _present(area.pending):
            raise ValueError(
                "Build publication is pending; run project build first"
            )
        safe_lock = _lock_reason(area.lock)
        for path, identity in area.files():
            reason = protection.reason(path)
            reason = reason or _ownership_reason(path, identity)
            reason = reason or safe_lock
            if reason:
                skipped.append(CleanEntry(area.scope, path, reason))
            elif identity is not None:
                entry = CleanEntry(area.scope, path, "Verified ownership")
                candidates.setdefault(
                    path, _Candidate(entry, identity, area.lock)
                )

    @staticmethod
    def _remove(
        candidate: "_Candidate",
        removed: list[CleanEntry],
        skipped: list[CleanEntry],
        failed: list[CleanEntry],
    ) -> None:
        entry = candidate.entry
        reason = _ownership_reason(entry.path, candidate.identity)
        if reason:
            skipped.append(CleanEntry(entry.scope, entry.path, reason))
            return
        try:
            entry.path.unlink()
        except OSError as error:
            failed.append(CleanEntry(entry.scope, entry.path, str(error)))
        else:
            removed.append(entry)


@dataclass(frozen=True)
class _Candidate:
    entry: CleanEntry
    identity: FileIdentity
    lock: Path


@dataclass(frozen=True)
class _Area:
    scope: str
    root: Path
    location: Path
    lock: Path
    read: Callable[[bytes], dict[Path, FileIdentity] | None]
    receipt: Path | None
    pending: Path | None
    artifacts: ArtifactReceipt | None = None

    def files(self) -> Iterator[tuple[Path, FileIdentity | None]]:
        if not self.location.is_dir():
            raise ValueError("Expected an output directory")
        if self.receipt is None:
            yield from self._archives()
            return
        try:
            tracked = self.read(regular_file(self.receipt))
        except FileNotFoundError as error:
            raise ValueError("No ownership receipt") from error
        if tracked is None:
            raise ValueError("Legacy receipt does not prove ownership")
        for path in _inventory(self.location):
            if path not in {self.receipt, self.lock}:
                yield path, tracked.get(path.relative_to(self.root))

    def _archives(self) -> Iterator[tuple[Path, FileIdentity | None]]:
        assert self.artifacts is not None
        for archive in sorted(self.location.glob("*.zip")):
            try:
                receipt = self.artifacts.archive_receipt(archive)
                tracked = self.read(regular_file(receipt)) or {}
            except (OSError, RuntimeError, ValueError):
                tracked = {}
            yield archive, tracked.get(Path(archive.name))


class _ProtectedPaths:
    def __init__(
        self,
        project: ProjectContext,
        *,
        build_root: Path | None = None,
        inputs: set[Path] | None = None,
    ):
        self._project = project
        self._build_root = build_root or project.root
        self._build_inputs = inputs or set()
        cache = ConfigurationCache(project.root)
        if _present(cache.path) and not cache.path.is_file():
            raise ConfigurationError(
                f"Invalid project configuration: {cache.path}"
            )
        config = cache.read_or_default()
        self._profiles = {
            path.resolve()
            for target in config.targets.values()
            for path in (
                target.profiles_root,
                target.profile_dir,
                target.plugins_dir,
            )
            if path.is_absolute()
        }
        installs = {
            target.plugins_dir / project.package_name
            for target in config.targets.values()
            if target.plugins_dir.is_absolute()
        }
        self._links = _link_targets(project.root, installs, self._build_root)
        self._editable_targets = EditableTargets(project.root).read()
        self._inputs = [
            *_declarations(project.project_settings),
            *_declarations(project.qgsmith_settings),
        ]

    def reason(self, path: Path, *, directory: bool = False) -> str:
        project = self._project
        local = path.is_relative_to(project.root)
        if (
            not (local or path.is_relative_to(self._build_root))
            or path.resolve() != path
        ):
            return "Outside the project or uses a symbolic link"
        relative = path.relative_to(project.root) if local else path
        if (
            self._protected(relative)
            or self._in_opencode(path)
            or self._in_environment(path)
        ):
            return "Protected project settings, environment or installation"
        if any(
            parent.is_mount()
            for parent in (path, *path.parents)
            if parent != project.root
            and (
                parent.is_relative_to(project.root)
                or parent.is_relative_to(self._build_root)
            )
        ):
            return "Output crosses a mount point"
        source = project.source_root
        if (source != project.root and path.is_relative_to(source)) or (
            directory and source.is_relative_to(path)
        ):
            return "Overlaps plugin sources"
        if any(path.is_relative_to(profile) for profile in self._profiles):
            return "Inside a configured QGIS profile"
        if directory:
            return ""
        if path in self._editable_targets:
            return "Target of an editable installation"
        if any(path.is_relative_to(target) for target in self._links):
            return "Target of a symbolic link"
        if path in self._build_inputs or (
            local and matches(relative.as_posix(), self._inputs)
        ):
            return "Declared project input"
        if project.settings("resources") and is_declared_qrc_input(
            project, path
        ):
            return "Declared Qt resource input"
        return ""

    @staticmethod
    def _protected(relative: Path) -> bool:
        return (
            bool(
                _PROTECTED_PARTS.intersection(
                    part.casefold() for part in relative.parts
                )
            )
            or relative.name.casefold() in _PROTECTED_FILES
            or relative.name.casefold().startswith(".qgsmith")
            or (
                ".qgsmith" in relative.parts
                and relative.parts[:2] != (".qgsmith", "cache")
            )
        )

    def _in_opencode(self, path: Path) -> bool:
        # A workspace under .opencode can host both a project and its build.
        # Other subtrees of that .opencode still hold protected settings.
        shared = set(self._project.root.parents) & set(path.parents)
        return any(
            parent.name.casefold() == ".opencode"
            for parent in (path, *path.parents)
            if not any(common.parent == parent for common in shared)
        )

    def _in_environment(self, path: Path) -> bool:
        return any(
            _present(parent / marker)
            for parent in (path, *path.parents)
            if parent.is_dir()
            if self._build_root != self._project.root
            or parent.is_relative_to(self._project.root)
            for marker in (
                "pyvenv.cfg",
                ".qgsmith-install.json",
                "profiles.ini",
            )
        )


def _present(path: Path) -> bool:
    return path.exists() or path.is_symlink()


def _lock_reason(path: Path) -> str:
    try:
        regular_file(path)
    except FileNotFoundError:
        return f"Missing publication lock: {path}"
    except (OSError, RuntimeError, ValueError) as error:
        return str(error)
    return ""


def _ownership_reason(path: Path, identity: FileIdentity | None) -> str:
    if identity is None:
        return "No ownership proof"
    try:
        if identity != file_identity(path):
            return "File differs from the ownership receipt"
    except (OSError, RuntimeError, ValueError) as error:
        return str(error)
    return ""


def _declarations(settings: dict) -> Iterator[str]:
    for key, value in settings.items():
        if isinstance(value, dict):
            yield from _declarations(value)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    yield from _declarations(item)
                elif isinstance(item, str) and key in {"files", "catalogs"}:
                    yield _declared_path(item, key)
        elif isinstance(value, str) and key in _PATH_SETTINGS and value != ".":
            yield _declared_path(value, key)


def _declared_path(value: str, key: str) -> str:
    return relative_path(value, key).as_posix().replace("{language}", "*")


def _inventory(root: Path) -> Iterator[Path]:
    for directory, folders, files in os.walk(root):
        parent = Path(directory)
        for name in sorted(folders + files):
            path = parent / name
            if path.is_symlink() or not path.is_dir():
                yield path
        folders.sort()


def _link_targets(
    root: Path, installations: set[Path], build_root: Path
) -> set[Path]:
    targets = set()
    for tree in (root, *sorted(installations)):
        for path in _links_in(tree):
            try:
                target = path.resolve()
            except (OSError, RuntimeError):
                continue
            if target.is_relative_to(root) or target.is_relative_to(
                build_root
            ):
                targets.add(target)
    return targets


def _links_in(root: Path) -> Iterator[Path]:
    if root.is_symlink():
        yield root
        return
    for directory, folders, files in os.walk(root):
        parent = Path(directory)
        folders[:] = [
            name for name in folders if name not in _LINK_SCAN_EXCLUDED
        ]
        yield from (
            parent / name
            for name in folders + files
            if (parent / name).is_symlink()
        )
