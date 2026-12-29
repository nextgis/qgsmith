# SPDX-License-Identifier: GPL-2.0-or-later

import json
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.paths import reject_python_cache

from .._contract import MANIFEST_VERSION
from ..catalogs.editor import empty_catalog, serialize, ts_message
from ..catalogs.project import analyze
from ..catalogs.reader import Catalog, Entry, Lookup, Snapshot, read_catalog
from ..checks.quality import form_count
from ..checks.release import ReleasePolicy
from ..config import locale, validate_source_language
from ..exchange.conversion import convert
from ..model import Analysis, IdKey, Key, Message, TextKey
from ..setup import RECEIPT

QmGeneration = Callable[[Path, bytes, "QtToolchain"], bytes]


@dataclass(frozen=True)
class Artifact:
    """Describe a verified QM and its runtime manifest entry."""

    path: Path
    language: str
    mode: str
    data: bytes
    domain: str = ""
    required_ids: tuple[str, ...] = ()
    plural_ids: tuple[str, ...] = ()

    def manifest(self) -> dict:
        record: dict = {
            "path": self.path.as_posix(),
            "mode": self.mode,
            "domain": self.domain,
            "language": locale(self.language),
        }
        if self.mode == "source":
            record.update(
                required_ids=self.required_ids,
                plural_ids=self.plural_ids,
                sha256=sha256(self.data).hexdigest(),
            )
        return record


@dataclass(frozen=True)
class RuntimeCatalog:
    """Normalize an individual lookup partition for Qt compilation.

    ID lookups use the ID as source in the empty context. A fallback repeats
    original text in every plural slot, including for unfinished entries.
    """

    catalog: Catalog

    def render(self, *, fallback: bool = False) -> bytes:
        language = self.catalog.language
        source = self.catalog.source_language or "en"
        root = empty_catalog(language, source, False).root
        for entry in self.catalog.entries.values():
            if entry.inactive:
                continue
            if not fallback:
                if not entry.ready:
                    self.check_default(entry.key)
                    continue
                check_numerus(entry, language)
            self._add(root, entry, fallback)
        return serialize(root)

    def check_default(self, key: Key) -> None:
        if not isinstance(key, TextKey) or not key.disambiguation:
            return
        default = self.catalog.entries.get(TextKey(key.context, key.source))
        if default and default.ready:
            raise ValueError(f"Default translation would shadow {key}")

    def _add(self, root: ET.Element, entry: Entry, fallback: bool) -> None:
        key = entry.key
        if isinstance(key, IdKey):
            message = Message("", key.id, numerus=entry.plural)
        else:
            message = Message(
                key.context, key.source, key.disambiguation, entry.plural
            )
        item = ts_message(root, message)
        translation = item.find("translation")
        if translation is None:
            raise ValueError(f"Missing translation for {key}")
        translation.attrib.clear()
        count = form_count(self.catalog.language) if entry.plural else 1
        texts = (entry.source,) * count if fallback else entry.translations
        targets = (
            translation.findall("numerusform")
            if entry.plural
            else [translation]
        )
        for target, text in zip(targets, texts, strict=True):
            if "❢" in text:
                target.set("variants", "yes")
                for variant in text.split("❢"):
                    ET.SubElement(target, "lengthvariant").text = variant
            else:
                target.text = text


@dataclass(frozen=True)
class QtToolchain:
    """Compile normalized TS and verify the resulting QM with matching Qt.

    Temporary files belong to one invocation. A tool warning, empty output or
    changed lookup is a failure even when the subprocess exits successfully.
    """

    compiler: str

    def compile(self, data: bytes) -> bytes:
        expected = read_catalog(data, Lookup.TEXT)
        # Reserve empty defaults so lrelease cannot promote a qualified
        # translation to the fallback for every other meaning of the text.
        defaults = dict.fromkeys(
            TextKey(key.context, key.source)
            for key in expected.entries
            if isinstance(key, TextKey) and key.disambiguation
        )
        for key in defaults:
            if key not in expected.entries:
                ts_message(expected.root, Message(key.context, key.source))
        if defaults:
            data = serialize(expected.root)
        qm = self._run(data)
        self.verify(expected, qm)
        return qm

    def verify(self, expected: Catalog, qm: bytes) -> None:
        """Require exact keys, forms and locale after binary conversion."""
        data = convert(qm, "qm", "ts", self.reader)
        actual = read_catalog(data, Lookup.TEXT)
        if locale(actual.language) != locale(expected.language):
            raise ValueError("Compiled QM changed target language")
        remaining = actual.entries.copy()
        for key, entry in expected.entries.items():
            if not isinstance(key, TextKey):
                raise ValueError("Expected normalized QM lookup keys")
            found = remaining.pop(key, None)
            self._verify_entry(entry, found, expected.language)
        if remaining:
            raise ValueError(f"Unexpected QM keys: {list(remaining)}")

    @property
    def reader(self) -> str:
        """Return the converter used to verify this compiler's output."""
        return "lconvert6" if self.compiler.endswith("6") else "lconvert"

    def _run(self, data: bytes) -> bytes:
        with TemporaryDirectory() as work:
            source = Path(work) / "catalog.ts"
            output = source.with_suffix(".qm")
            source.write_bytes(data)
            process = subprocess.run(
                [
                    self.compiler,
                    "-nounfinished",
                    str(source),
                    "-qm",
                    str(output),
                ],
                capture_output=True,
                check=False,
            )
            if (
                process.returncode
                or process.stderr.strip()
                or not output.is_file()
            ):
                raise ValueError(
                    "Qt lrelease failed or produced diagnostics; "
                    "check the catalog and Qt tools "
                    f"(exit {process.returncode})"
                )
            qm = output.read_bytes()
        if not qm:
            raise ValueError(f"{self.compiler} produced an empty catalog")
        return qm

    @staticmethod
    def _verify_entry(
        expected: Entry, actual: Entry | None, language: str
    ) -> None:
        if actual is None or actual.translations != expected.translations:
            raise ValueError(
                f"Compiled QM changed lookup or forms: {expected.key}"
            )
        if actual.plural != expected.plural:
            if form_count(language) != 1 or actual.plural != (
                "%n" in expected.source
            ):
                raise ValueError(
                    f"Compiled QM changed numerus: {expected.key}"
                )
        check_numerus(expected, language)


@dataclass
class Delivery:
    """Separate plugin metadata from the catalogs compiled for runtime.

    Preparation leaves the analyzed XML and entries available for updates.
    Selections apply only after project-wide ID validation.
    """

    analysis: Analysis
    catalogs: dict[str, Snapshot] = field(default_factory=dict)
    localized_metadata: dict[str, dict[str, str | list[str]]] = field(
        default_factory=dict
    )

    def compile(
        self,
        project: ProjectContext,
        *,
        release: bool,
        generate: QmGeneration | None = None,
    ) -> dict[Path, bytes]:
        """Produce QMs and manifest after validating the release policy.

        :param generate: Optional delivery of verified QM bytes for each
            package-relative target and its exact normalized TS input.
        """
        if release:
            ReleasePolicy(self).check(project)
        managed = (project.source_root / "i18n" / RECEIPT).is_file()
        if not (self.catalogs or self.analysis.id_owners):
            return bundle([]) if managed else {}
        artifacts = self.artifacts(project, generate=generate)
        if (
            managed
            or self.analysis.domains
            or any(
                s.policy is Lookup.ID
                or s.catalog.root.tag != "TS"
                or any(isinstance(k, IdKey) for k in s.catalog.entries)
                for s in self.catalogs.values()
            )
            or self.analysis.id_owners
        ):
            return bundle(artifacts)
        return {a.path: a.data for a in artifacts}

    def output_origins(
        self, project: ProjectContext, outputs: dict[Path, bytes]
    ) -> dict[Path, str]:
        """Describe compiled outputs for conflicts with other build inputs."""
        root = Path(project.name)
        origins = dict.fromkeys(
            outputs, "generated i18n manifest or ID fallback"
        )
        for name in self.catalogs:
            path = root / (project.root / name).relative_to(
                project.source_root
            )
            for target in (
                path.with_suffix(".qm"),
                path.with_name(path.stem + "_id.qm"),
            ):
                if target in outputs:
                    origins[target] = name
        return origins

    def artifacts(
        self,
        project: ProjectContext,
        tool: str = "lrelease",
        *,
        domain: list[str] | None = None,
        language: list[str] | None = None,
        generate: QmGeneration | None = None,
    ) -> list[Artifact]:
        """Compile selected locales and prepend their domain fallbacks."""
        if not (self.catalogs or self.analysis.id_owners):
            raise ValueError("Cannot compile catalogs: no catalogs or IDs")
        sources = _SourceCatalogs(self.analysis, self.catalogs)
        compiler = _QmCompiler(QtToolchain(tool), sources.domains, generate)
        languages = set(map(locale, language or []))
        artifacts = []
        for name, snapshot in self.catalogs.items():
            if domain and snapshot.domain not in domain:
                continue
            if languages and (
                locale(snapshot.catalog.language) not in languages
            ):
                continue
            relative = (project.root / name).relative_to(project.source_root)
            artifacts.extend(compiler.parts(relative, snapshot))
        if languages - {locale(a.language) for a in artifacts}:
            raise ValueError(
                "No catalog matches the requested language and domain"
            )
        for owner, source in sources.catalogs.items():
            if not domain or owner in domain:
                artifacts.insert(0, compiler.fallback(owner, source))
        if domain and set(domain) - (
            {a.domain for a in artifacts}
            | {s.domain for s in self.catalogs.values()}
        ):
            raise ValueError(f"No catalogs for domain: {domain}")
        if len({a.path for a in artifacts}) != len(artifacts):
            raise ValueError("Conflicting QM output paths")
        return artifacts

    def catalog_inputs(
        self, project: ProjectContext
    ) -> Iterator[tuple[str, Path, Snapshot]]:
        """Plan the same catalog partitions used for runtime delivery."""
        sources = _SourceCatalogs(self.analysis, self.catalogs)
        for name, snapshot in self.catalogs.items():
            path = (project.root / name).relative_to(project.source_root)
            for part in catalog_partitions(
                snapshot, ids_active=snapshot.domain in sources.domains
            ):
                yield name, qm_target(path, part.policy), part

    def separate_metadata(self, snapshot: Snapshot) -> Snapshot:
        result = self.analysis
        if snapshot.domain != result.source_domains["pyproject.toml"]:
            return snapshot
        catalog = snapshot.catalog
        entries = catalog.entries.copy()
        messages = result.for_domain(snapshot.domain)
        language = catalog.language.replace("-", "_")
        keys = [
            key
            for key in entries
            if isinstance(key, TextKey)
            and key.context == result.metadata_context
        ]
        for key in keys:
            entry = entries.pop(key)
            if key in messages and entry.ready and key.disambiguation:
                fields = self.localized_metadata.setdefault(language, {})
                text = entry.translations[0]
                fields[key.disambiguation] = (
                    text.split(",")
                    if key.disambiguation == "keywords"
                    else text
                )
        return replace(snapshot, catalog=replace(catalog, entries=entries))

    @classmethod
    def prepare(cls, result: Analysis) -> "Delivery":
        if not result.complete:
            raise ValueError(f"Cannot compile catalogs:\n{result.errors()}")
        plan = cls(result)
        for name, snapshot in result.catalogs.snapshots.items():
            source = snapshot.effective_source_language
            if source and source != snapshot.catalog.source_language:
                catalog = replace(snapshot.catalog, source_language=source)
                snapshot = replace(snapshot, catalog=catalog)
            plan._check_new_keys(name, snapshot)
            if result.metadata_context and Lookup.TEXT in snapshot.modes:
                snapshot = plan.separate_metadata(snapshot)
            plan.catalogs[name] = snapshot
        return plan

    def _check_new_keys(self, name: str, snapshot: Snapshot) -> None:
        plan = self.analysis.catalogs.plan(name).changes
        runtime = RuntimeCatalog(snapshot.catalog)
        for key in plan["added"] + plan["restored"]:
            if isinstance(key, TextKey) and (
                key.context == self.analysis.metadata_context
            ):
                continue
            try:
                runtime.check_default(key)
            except ValueError as error:
                raise ValueError(f"{name}: {error}") from error


def check_numerus(entry: Entry, language: str) -> None:
    if entry.element.tag == "message":
        forms = entry.element.findall("translation/numerusform")
        if bool(forms) != entry.plural:
            raise ValueError(f"Inconsistent numerus markup: {entry.key}")
    if entry.plural and len(entry.translations) != form_count(language):
        raise ValueError(f"Wrong numerus form count: {entry.key}")


def analyze_delivery(
    project: ProjectContext, *, output: Path | None = None
) -> Delivery:
    result = analyze(project, catalog_action="compare", output=output)
    return Delivery.prepare(result)


def compile_project(
    project: ProjectContext,
    tool: str = "lrelease",
    *,
    domain: list[str] | None = None,
    language: list[str] | None = None,
) -> list[Artifact]:
    delivery = analyze_delivery(project)
    return delivery.artifacts(project, tool, domain=domain, language=language)


def source_entry(key: IdKey, message: Message) -> Entry:
    if not message.source:
        raise ValueError(f"Missing source for {key.id}")
    return Entry(
        key,
        message.source,
        message.numerus,
        "unfinished",
        (),
        ET.Element("message"),
    )


def bundle(artifacts: list[Artifact]) -> dict[Path, bytes]:
    files = {a.path: a.data for a in artifacts}
    manifest = [a.manifest() for a in artifacts]
    files[Path("i18n/catalogs.json")] = json.dumps(
        {"version": MANIFEST_VERSION, "catalogs": manifest}, indent=2
    ).encode()
    return files


class _SourceCatalogs:
    """Reconcile active ID originals across locales and extracted messages.

    The reader resolves explicit project locales before compilation. Without
    one, the first catalog establishes its domain's fallback locale spelling.
    Only nonempty domains produce fallbacks.
    """

    @property
    def domains(self) -> set[str]:
        return set(self.catalogs)

    def __init__(self, result: Analysis, snapshots: dict[str, Snapshot]):
        self._owners = result.id_owners.copy()
        self.catalogs: dict[str, Catalog] = {}
        for snapshot in snapshots.values():
            if snapshot.accepts_ids:
                self._collect(snapshot, result.source_language)
        for identifier, domain in result.id_owners.items():
            key = IdKey(identifier)
            message = result.for_domain(domain)[key]
            source = self._domain(domain, result.source_language)
            entry = source.entries.get(key)
            if entry and entry.source != message.source:
                raise ValueError(f"Update stale source for ID {identifier}")
            if not entry:
                source.add(source_entry(key, message))
        for name, snapshot in snapshots.items():
            self._check_text(name, snapshot.catalog)
        self.catalogs = {d: c for d, c in self.catalogs.items() if c.entries}

    def _domain(self, domain: str, language: str) -> Catalog:
        if domain not in self.catalogs:
            self.catalogs[domain] = Catalog(
                language, language, {}, ET.Element("TS")
            )
        return self.catalogs[domain]

    def _collect(self, snapshot: Snapshot, default: str) -> None:
        domain = snapshot.domain
        language = snapshot.catalog.source_language or default
        source = self._domain(domain, language)
        if locale(source.language) != locale(language):
            raise ValueError(f"Conflicting source languages in {domain!r}")
        for identifier in snapshot.catalog.active_ids():
            key = IdKey(identifier)
            entry = snapshot.catalog.entries[key]
            if self._owners.setdefault(identifier, domain) != domain:
                raise ValueError(f"ID collision across domains: {key}")
            previous = source.entries.setdefault(key, entry)
            same = entry.source == previous.source
            if not entry.source or not same or entry.plural != previous.plural:
                raise ValueError(f"Conflicting source definitions for {key}")

    def _check_text(self, name: str, catalog: Catalog) -> None:
        for key, entry in catalog.entries.items():
            if (
                isinstance(key, TextKey)
                and not key.context
                and key.source in self._owners
                and entry.ready
            ):
                raise ValueError(
                    f"{name}: text key collides with ID {key.source}"
                )


@dataclass(frozen=True)
class _QmCompiler:
    """Compile separate text and ID partitions with one Qt toolchain."""

    tool: QtToolchain
    active_domains: set[str]
    generate: QmGeneration | None

    def parts(self, path: Path, snapshot: Snapshot) -> list[Artifact]:
        parts = catalog_partitions(
            snapshot, ids_active=snapshot.domain in self.active_domains
        )
        return [self._compile(path, part) for part in parts]

    def fallback(self, domain: str, source: Catalog) -> Artifact:
        language = validate_source_language(source.language)
        data = RuntimeCatalog(source).render(fallback=True)
        path = Path("i18n") / domain / f"ids_source_{language}.qm"
        reject_python_cache(path)
        ids = tuple(sorted(source.identifiers))
        plurals = tuple(k for k in ids if source.entries[IdKey(k)].plural)
        return Artifact(
            path,
            language,
            "source",
            self._generate(path, data),
            domain,
            ids,
            plurals,
        )

    def _compile(self, path: Path, snapshot: Snapshot) -> Artifact:
        catalog = snapshot.catalog
        if not catalog.language:
            raise ValueError(f"Missing language: {path}")
        target = qm_target(path, snapshot.policy)
        reject_python_cache(target)
        data = RuntimeCatalog(catalog).render()
        return Artifact(
            target,
            catalog.language,
            snapshot.policy.value,
            self._generate(target, data),
            snapshot.domain,
        )

    def _generate(self, path: Path, data: bytes) -> bytes:
        if self.generate is not None:
            return self.generate(path, data, self.tool)
        return self.tool.compile(data)


def qm_target(path: Path, mode: Lookup) -> Path:
    """Return the runtime QM filename for one lookup partition."""
    suffix = "_id.qm" if mode is Lookup.ID else ".qm"
    return path.with_name(path.stem + suffix)


def catalog_partitions(
    snapshot: Snapshot, *, ids_active: bool
) -> list[Snapshot]:
    """Select the lookup partitions that need compiled outputs."""
    result = []
    for mode in snapshot.modes:
        if mode is Lookup.ID and not ids_active:
            continue
        part = snapshot.partition(mode)
        if (
            len(snapshot.modes) > 1
            and not part.catalog.entries
            and (mode is Lookup.ID or snapshot.catalog.entries)
        ):
            continue
        result.append(part)
    return result
