# SPDX-License-Identifier: GPL-2.0-or-later

"""Check release coverage against active source keys, including missing IDs."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from qgsmith.features.project.context import ProjectContext

from ..catalogs.reader import Catalog, Lookup
from ..config import locale, project_config
from ..model import IdKey, Message

if TYPE_CHECKING:
    from ..compilation.compiler import Delivery


@dataclass(frozen=True)
class ReleasePolicy:
    """Check ID safety and per-language coverage before invoking Qt tools."""

    delivery: "Delivery"

    def check(self, project: ProjectContext) -> None:
        thresholds = project_config(project).coverage
        for path, snapshot in self.delivery.catalogs.items():
            if snapshot.accepts_ids:
                self._ids(path, snapshot.partition(Lookup.ID).catalog)
        messages = self.delivery.analysis.all_messages()
        for message in messages:
            if message.id and (
                not (message.source or "").strip()
                or message.source == message.id
            ):
                raise ValueError(
                    f"ID has no distinct fallback text: {message.id}"
                )
        for language, minimum in thresholds.items():
            self._coverage(messages, language, minimum)

    @staticmethod
    def _ids(path: str, catalog: Catalog) -> None:
        for key, entry in catalog.entries.items():
            if entry.inactive:
                continue
            if not isinstance(key, IdKey):
                raise ValueError(f"Expected ID key in {path}")
            if entry.source == key.id or not entry.source.strip():
                raise ValueError(f"{path}: missing fallback text for {key}")
            forms = entry.translations
            if entry.ready and any(key.id in f.split("❢") for f in forms):
                reason = f"translation exposes technical ID {key}"
                raise ValueError(f"{path}: {reason}")

    def _coverage(
        self, messages: list[Message], language: str, minimum: int
    ) -> None:
        catalogs = {
            (s.domain, mode): s.catalog
            for s in self.delivery.catalogs.values()
            for mode in s.modes
            if locale(s.catalog.language) == language
        }
        if not catalogs:
            raise ValueError(f"Missing required release language: {language}")
        fields = {
            key
            for lang, values in self.delivery.localized_metadata.items()
            if locale(lang) == language
            for key in values
        }
        context = self.delivery.analysis.metadata_context
        finished = 0
        for message in messages:
            group = (message.domain, Lookup.of(message.key))
            catalog = catalogs.get(group)
            entry = catalog.entries.get(message.key) if catalog else None
            if message.context == context and message.disambiguation:
                finished += message.disambiguation in fields
            elif entry and entry.ready and entry.source == message.source:
                finished += 1
        if finished * 100 < minimum * len(messages):
            raise ValueError(
                f"Release coverage for {language}: "
                f"{finished}/{len(messages)}; "
                f"required {minimum}%"
            )
