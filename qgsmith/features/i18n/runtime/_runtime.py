# SPDX-License-Identifier: GPL-2.0-or-later

"""Standalone Qt catalog loader for packaged plugins."""

import json
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path

from qgis.PyQt.QtCore import QCoreApplication, QTranslator

from ._locale import interface_language

MANIFEST_VERSION = 1
_PLURAL_COUNTS = (1, 2, 0, 3, 5, 11, 20, 100)


class Translations:
    """Manage one plugin's Qt translators across reloads and plugin unload.

    Keep the instance alive while translations are in use. Call ``unload``
    before discarding it. Each successful load replaces this instance's
    entire selection, including when switching to a single domain.

    :ivar installed: Strong references in installation order, managed here.
    """

    def __init__(
        self,
        root: Path | None = None,
        application: QCoreApplication | None = None,
        factory: Callable[[], QTranslator] | None = None,
    ) -> None:
        """Bind the plugin root and Qt services without loading catalogs.

        :param root: Directory containing ``i18n/catalogs.json``. Defaults
            to the parent of the installed runtime package.
        :param application: Host, defaulting to the current Qt application.
        :param factory: Create a fresh translator per QM; defaults to Qt's
            QTranslator.
        :raises RuntimeError: If Qt services are unavailable after resolution.
        """
        self.root = (root or Path(__file__).parent.parent).resolve()
        if application is None:
            application = QCoreApplication.instance()
        if application is None:
            raise RuntimeError(
                "Initialize the Qt application before translations"
            )
        self.application = application
        self.factory = factory or QTranslator
        self.installed: list[QTranslator] = []

    def load(
        self, language: str | None = None, *, domain: str | None = None
    ) -> None:
        """Load source ID fallbacks, then increasingly specific locales.

        Validate all selected files before removing current translators.
        An empty selection clears the previous installation. On installation
        failure, remove newly installed translators and attempt to reinstall
        the previous set. Restoration itself can fail.

        :param language: Locale such as ``pt-BR``; defaults to the QGIS
            interface language. Matching ignores case and treats hyphens
            and underscores alike.
        :param domain: Exact manifest domain, or ``None`` for all domains.
        :raises OSError: If the manifest or source QM cannot be read.
        :raises ValueError: For an unknown domain, unsupported manifest,
            rejected catalog or failed source ID verification.
        :raises RuntimeError: If Qt refuses installation or restoration.
        """
        manifest = _Manifest(self.root / "i18n/catalogs.json")
        selected = manifest.select(language or interface_language(), domain)

        translators = [self._read(item) for item in selected]
        self._replace(translators)

    def unload(self) -> None:
        """Request removal in reverse order and release owned references.

        Ignore Qt's removal return value. Repeated calls on an empty
        installation have no effect.
        """
        while self.installed:
            self.application.removeTranslator(self.installed.pop())

    def _replace(self, translators: list[QTranslator]) -> None:
        previous = self.installed.copy()
        self.unload()

        try:
            self._install(translators)
        except RuntimeError:
            self.unload()
            self._install(previous)
            raise

    def _read(self, item: dict) -> QTranslator:
        name = item["path"]
        path = (self.root / name).resolve()
        translator = self.factory()

        if (
            not path.is_relative_to(self.root)
            or not path.is_file()
            or not translator.load(str(path))
        ):
            raise ValueError(f"Cannot load catalog: {name}")

        if item["mode"] == "source":
            _SourceCatalog(item, translator).verify(path)

        return translator

    def _install(self, translators: list[QTranslator]) -> None:
        for translator in translators:
            if translator.isEmpty():
                continue
            if not self.application.installTranslator(translator):
                raise RuntimeError("Could not install Qt translator")
            self.installed.append(translator)


class _Manifest:
    """Select catalogs in Qt installation order within the requested domain."""

    def __init__(self, path: Path) -> None:
        document = json.loads(path.read_text(encoding="utf-8"))
        if (
            not isinstance(document, dict)
            or document.get("version") != MANIFEST_VERSION
        ):
            raise ValueError(
                f"Unsupported translation manifest version: {path}"
            )

        catalogs = document.get("catalogs")
        if not isinstance(catalogs, list):
            raise ValueError(f"Invalid translation manifest: {path}")
        self._catalogs = catalogs

    def select(self, language: str, domain: str | None) -> list[dict]:
        catalogs = self._catalogs
        if domain is not None:
            catalogs = [c for c in catalogs if c["domain"] == domain]
            if not catalogs:
                raise ValueError(f"Unknown translation domain: {domain}")

        selected = self._fallbacks(catalogs)
        parts = language.replace("-", "_").lower().split("_")
        for end in range(1, len(parts) + 1):
            code = "_".join(parts[:end])
            selected.extend(
                c
                for c in catalogs
                if c["mode"] != "source" and c["language"] == code
            )
        return selected

    @staticmethod
    def _fallbacks(catalogs: list[dict]) -> list[dict]:
        sources = [c for c in catalogs if c["mode"] == "source"]
        domains = {c["domain"] for c in sources}
        for catalog in catalogs:
            if catalog["mode"] == "id" and catalog["domain"] not in domains:
                raise ValueError("Missing source language ID catalog")
        return sources


class _SourceCatalog:
    """Check required translations and file integrity before installation."""

    def __init__(self, item: dict, translator: QTranslator) -> None:
        self._translator = translator
        name = item["path"]
        self._name = name
        if translator.isEmpty():
            raise ValueError(f"Empty source language ID catalog: {name}")

        ids = item.get("required_ids")
        plurals = item.get("plural_ids")
        if (
            not isinstance(ids, list)
            or not ids
            or not all(isinstance(key, str) and key for key in ids)
        ):
            raise ValueError(f"Invalid required_ids in manifest for {name}")
        if (
            not isinstance(plurals, list)
            or not all(isinstance(key, str) for key in plurals)
            or not set(plurals).issubset(ids)
        ):
            raise ValueError(f"Invalid plural_ids in manifest for {name}")

        self._ids = ids
        self._plurals = set(plurals)
        self._digest = item.get("sha256")

    def verify(self, path: Path) -> None:
        for key in self._ids:
            if not self._translator.translate("", key):
                raise ValueError(f"Missing source ID {key} in {self._name}")
            if key in self._plurals:
                self._verify_forms(key)

        if sha256(path.read_bytes()).hexdigest() != self._digest:
            raise ValueError(f"Source QM SHA-256 mismatch: {self._name}")

    def _verify_forms(self, key: str) -> None:
        for count in _PLURAL_COUNTS:
            if not self._translator.translate("", key, None, count):
                raise ValueError(
                    f"Missing form n={count} for {key} in {self._name}"
                )
