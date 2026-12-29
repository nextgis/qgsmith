# SPDX-License-Identifier: GPL-2.0-or-later

import io
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.parsers import expat

from qgsmith.infrastructure.filesystem.atomic import Replacement

from ..config import locale
from ..model import Analysis, CatalogPlan
from .editor import CatalogEditor
from .reader import Lookup, Snapshot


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
        """Bind approval to the project root and entire selected batch."""
        digest = sha256()
        digest.update(
            repr(("qgsmith-removal", str(self.root.resolve()))).encode()
        )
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


def document_notes(data: bytes) -> list[tuple[str, ...]]:
    notes: list[tuple[str, ...]] = []
    parser = expat.ParserCreate()
    parser.CommentHandler = lambda text: notes.append((text,))
    parser.ProcessingInstructionHandler = lambda name, value: notes.append(
        (name, value)
    )
    parser.Parse(data, True)
    return notes
