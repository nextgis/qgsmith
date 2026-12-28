import io
import os
import stat
from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree as ET
from xml.parsers import expat

from ._catalogs import Lookup, Snapshot
from ._editor import CatalogEditor
from .config import locale
from .model import Analysis, CatalogPlan


@dataclass(frozen=True)
class Replacement:
    """Bind output bytes to an absolute, resolved target and expected state.

    ``original=None`` requires a new file. Equal byte strings make this a
    guard: the batch verifies the file but never replaces it.
    """

    target: Path
    original: bytes | None
    data: bytes
    summary: tuple[tuple[str, int], ...] = ()

    def verify(self) -> None:
        """Reject symlinks, unresolved paths and changes since preparation.

        :raises ValueError: If the path or observed bytes violate the guard.
        :raises OSError: If the current file cannot be read.
        """
        if self.target.resolve() != self.target or self.target.is_symlink():
            raise ValueError(f"Unsafe output path: {self.target}")
        actual = self.target.read_bytes() if self.target.exists() else None
        if actual != self.original:
            raise ValueError(f"Concurrent change: {self.target}")

    def stage(self, stack: ExitStack) -> Path:
        """Verify and sync a temporary sibling in the existing directory.

        The caller's stack owns cleanup even if staging fails. Preserve the
        existing mode on replacement and check the staged bytes before use.
        """
        self.verify()
        with NamedTemporaryFile(
            dir=self.target.parent, delete=False
        ) as stream:
            path = Path(stream.name)
            stack.callback(path.unlink, missing_ok=True)
            stream.write(self.data)
            stream.flush()
            os.fsync(stream.fileno())
        if self.original is not None:
            path.chmod(stat.S_IMODE(self.target.stat().st_mode))
        if path.read_bytes() != self.data:
            raise ValueError(f"Staging failed: {self.target}")
        return path


class CommitError(ValueError):
    """Report a failure during publication, chaining the original error.

    :ivar updated: Targets already published in order, possibly empty.
        They remain in place; reanalyze the files before retrying.
    """

    def __init__(self, error: Exception, updated: list[Path]):
        self.updated = updated
        paths = ", ".join(map(str, updated))
        super().__init__(
            f"{error}; already updated: {paths}" if paths else str(error)
        )


class PrimaryCatalogs:
    """Enforce one primary per domain, normalized locale and lookup mode."""

    def __init__(self) -> None:
        self._paths: dict[tuple[str, str, Lookup], str] = {}

    def languages(self, domain: str) -> set[str]:
        return {lang for owner, lang, _ in self._paths if owner == domain}

    def covers(self, domain: str, language: str, policy: Lookup) -> bool:
        return (domain, locale(language), policy.modes[0]) in self._paths

    def add(self, path: str, snapshot: Snapshot) -> None:
        if Path(path).suffix not in {".ts", ".xlf", ".xliff"}:
            raise ValueError(f"Invalid catalog path: {path}")
        language = locale(snapshot.catalog.language)
        if not language:
            raise ValueError(f"Missing target language: {path}")
        for mode in snapshot.modes:
            identity = (snapshot.domain, language, mode)
            if identity in self._paths:
                previous = self._paths[identity]
                raise ValueError(
                    f"Ambiguous primary catalogs: {previous}, {path}"
                )
            self._paths[identity] = path


@dataclass(frozen=True)
class CatalogWrites:
    """Prepare a complete review without creating directories or files.

    Each preparation revalidates approval and ownership. Unchanged files
    remain in the batch as concurrency guards.
    """

    root: Path
    analysis: Analysis

    @property
    def token(self) -> str | None:
        """Bind approval to the entire selected batch, including additions."""
        digest = sha256()
        count = 0
        for path, snapshot, plan in self.analysis.catalogs.compared():
            removed = plan.changes.get("removed", [])
            count += len(removed)
            digest.update(repr((path, snapshot.domain, removed)).encode())
            digest.update(snapshot.data or b"")
        return digest.hexdigest()[:16] if count else None

    def prepare(self, approval: str | None = None) -> list[Replacement]:
        """Reject incomplete plans, stale approvals and unsafe edits."""
        if not self.analysis.complete:
            raise ValueError("Incomplete analysis; no catalogs written")
        planned = self.analysis.catalogs.planned()
        if self.token != approval:
            raise ValueError(
                "Review --no-obsolete --dry-run and supply "
                "--confirm-removal TOKEN"
            )
        outputs = []
        primary = PrimaryCatalogs()
        for path, snapshot, plan in planned:
            primary.add(path, snapshot)
            outputs.append(self._render(path, snapshot, plan))
        return outputs

    def _render(
        self, path: str, snapshot: Snapshot, plan: CatalogPlan
    ) -> Replacement:
        target = self.root / path
        if not target.resolve().is_relative_to(self.root):
            raise ValueError(f"Invalid catalog path: {path}")
        messages = self.analysis.for_domain(snapshot.domain)
        data = CatalogEditor(snapshot, path, plan, messages).render()
        if snapshot.data != data:
            XmlRewrite(snapshot.data, data).validate()
        return Replacement(target, snapshot.data, data)


@dataclass(frozen=True)
class XmlRewrite:
    """Guard document information that ElementTree cannot reliably retain."""

    original: bytes | None
    data: bytes

    def validate(self) -> None:
        original = self.original
        if not original:
            return
        if document_notes(original) != document_notes(self.data):
            raise ValueError(
                "Document-level XML comments or instructions would be lost"
            )
        if b"<!DOCTYPE" in original and b"<!DOCTYPE TS>" not in original:
            raise ValueError("Unsupported catalog doctype")
        if b"xmlns:" in original and self._uses_prefixes(original):
            raise ValueError("Cannot safely rewrite namespace-valued XML")

    def _uses_prefixes(self, original: bytes) -> bool:
        prefixes = {
            prefix
            for _, (prefix, _) in ET.iterparse(
                io.BytesIO(original), events=("start-ns",)
            )
            if prefix
        }
        for element in ET.fromstring(original).iter():
            values = [*element.attrib.values(), element.text or ""]
            if any(f"{p}:" in v for p in prefixes for v in values):
                return original != self.data
        return False


def commit_files(files: list[Replacement]) -> list[Path]:
    """Stage changes, verify the entire batch, then publish in input order.

    Parent directories must exist. Each changed file is checked again just
    before linking a new target or atomically replacing an existing one.
    Checks do not lock out other writers. The batch has no rollback.

    :return: Published paths, excluding unchanged guards.
    :raises CommitError: On publication or subsequent cleanup failure.
    :raises ValueError: On duplicate paths or failed preflight checks.
    :raises OSError: On staging or preflight failure.
    """
    updated: list[Path] = []
    if len({f.target for f in files}) != len(files):
        raise ValueError("Duplicate output paths")
    try:
        with ExitStack() as stack:
            _publish(files, stack, updated)
    except OSError as error:
        if updated:
            raise CommitError(error, updated) from error
        raise
    return updated


def _publish(
    files: list[Replacement], stack: ExitStack, updated: list[Path]
) -> None:
    staged = [
        (file, file.stage(stack))
        for file in files
        if file.data != file.original
    ]
    for file in files:
        file.verify()
    try:
        for file, path in staged:
            file.verify()
            if file.original is None:
                os.link(path, file.target)
            else:
                os.replace(path, file.target)
            updated.append(file.target)
    except (ValueError, OSError) as error:
        raise CommitError(error, updated) from error


def document_notes(data: bytes) -> list[tuple[str, ...]]:
    notes: list[tuple[str, ...]] = []
    parser = expat.ParserCreate()
    parser.CommentHandler = lambda text: notes.append((text,))
    parser.ProcessingInstructionHandler = lambda name, value: notes.append(
        (name, value)
    )
    parser.Parse(data, True)
    return notes
