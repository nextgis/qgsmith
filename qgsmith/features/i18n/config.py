# SPDX-License-Identifier: GPL-2.0-or-later

import re
from dataclasses import dataclass, replace
from pathlib import Path

from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.paths import matches

from .catalogs.reader import Lookup
from .extraction.python import Contract

_LANGUAGE = re.compile(
    r"[A-Za-z]{2,3}(?:[-_][A-Za-z]{4})?"
    r"(?:[-_](?:[A-Za-z]{2}|[0-9]{3}))?"
)


@dataclass(frozen=True)
class Domain:
    """Resolve catalog templates and declared languages for one source set."""

    include: list[str]
    exclude: list[str]
    catalogs: list[tuple[str, Lookup]]
    runtime: str | None = None
    languages: tuple[str, ...] = ()

    @property
    def supports_metadata(self) -> bool:
        """Return whether a configured catalog accepts text keys."""
        return any(Lookup.TEXT in mode.modes for _, mode in self.catalogs)

    @property
    def patterns(self) -> list[tuple[str, Lookup]]:
        return [
            (p.replace("{language}", "*"), mode) for p, mode in self.catalogs
        ]

    def infer_language(self, path: Path) -> str:
        """Infer a missing language only from an unambiguous template."""
        candidates = set()
        for pattern, _ in self.catalogs:
            template = Path(pattern)
            if template.parent != path.parent or (
                template.suffix != path.suffix
            ):
                continue
            prefix, token, suffix = template.stem.partition("{language}")
            name = path.stem
            if token and name.startswith(prefix) and name.endswith(suffix):
                candidates.add(name[len(prefix) : len(name) - len(suffix)])
        if not candidates:
            for language in self.languages:
                if locale(language) == locale(path.stem):
                    return language
        if len(candidates) == 1:
            value = candidates.pop()
            if re.fullmatch(
                r"[a-z]{2,3}(?:[-_][A-Za-z]{4})?"
                r"(?:[-_](?:[A-Za-z]{2}|[0-9]{3}))?",
                value,
            ):
                return value
        raise ValueError(
            f"Missing target language: {path}; declare languages or use a "
            "{language} template"
        )

    def declared_locale(self, path: Path, actual: str) -> str:
        """Recover a neutral locale expanded by Linguist on save."""
        if not self.languages or locale(actual) in {
            locale(v) for v in self.languages
        }:
            return actual
        for language in self.languages:
            if locale(actual).startswith(locale(language) + "_") and any(
                filename(pattern, language) == path
                for pattern, _ in self.catalogs
            ):
                return language
        return actual

    def output(self, language: str, lookup: str | None) -> Path:
        """Select a single writable template for an explicit add request."""
        candidates = set()
        for pattern, policy in self.catalogs:
            if lookup and policy.value != lookup:
                continue
            if path := filename(pattern, language):
                candidates.add(path)
        if len(candidates) == 1:
            return candidates.pop()
        if lookup is None and len({mode for _, mode in self.catalogs}) > 1:
            raise ValueError(
                "Mixed catalogs: specify --lookup text or --lookup id, "
                "or use --output PATH."
            )
        raise ValueError(
            "Specify --output PATH or configure a {language} template"
        )


@dataclass(frozen=True)
class Configuration:
    """Validated project policy shared by extraction, updates and delivery."""

    language: str
    include: list[str]
    exclude: list[str]
    rules: dict[str, Contract]
    domains: dict[str, Domain]
    metadata_domain: str | None
    coverage: dict[str, int]
    locations: str | None
    explicit_source_language: bool

    def validate_selection(self, names: list[str] | None) -> None:
        if names and ("" in names or set(names) - self.domains.keys()):
            raise ValueError(f"Unknown translation domain: {names}")


def locale(name: str) -> str:
    return name.replace("-", "_").lower()


def validate_source_language(value: object) -> str:
    """Accept language, optional script and optional territory for TS/QM."""
    if not isinstance(value, str) or not _LANGUAGE.fullmatch(value):
        raise ValueError(f"Invalid source language: {value!r}")
    return value


def filename(pattern: str, language: str) -> Path | None:
    path = Path(pattern)
    if any(c in str(path.parent) for c in "*?[{"):
        return None
    if path.stem == "*":
        return path.with_name(language + path.suffix)
    if "{language}" in path.name and not any(c in path.name for c in "*?["):
        return path.with_name(path.name.replace("{language}", language))
    return None


def catalog_patterns(options: dict) -> list[tuple[str, Lookup]]:
    lookup = options.get("lookup", "text")
    if lookup not in ("text", "id") or (
        "catalogs" in options and "lookup" in options
    ):
        raise ValueError("Choose lookup text or id with files only")
    if "catalogs" not in options:
        return [
            (pattern, Lookup(lookup) if "lookup" in options else Lookup.AUTO)
            for pattern in patterns(options.get("files", []))
        ]
    if "files" in options:
        raise ValueError("Choose either i18n.files or i18n.catalogs")
    groups = options["catalogs"]
    if not isinstance(groups, list) or not groups:
        raise ValueError("Expected a non-empty array of i18n.catalogs tables")
    result = []
    allowed = ({"files"}, {"files", "lookup"})
    for group in groups:
        if not isinstance(group, dict) or group.keys() not in allowed:
            raise ValueError("Expected files and optional lookup")
        files = patterns(group["files"])
        lookup = group.get("lookup", "text")
        if not files or lookup not in ("text", "id"):
            raise ValueError(
                "Expected catalog files and lookup 'text' or 'id'"
            )
        policy = Lookup(lookup) if "lookup" in group else Lookup.AUTO
        result.extend((pattern, policy) for pattern in files)
    modes = {mode for _, mode in result}
    if Lookup.AUTO in modes and len(modes) > 1:
        raise ValueError(
            "Specify lookup for all split groups or omit it throughout"
        )
    return result


def domain(name: str, options: object) -> Domain:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name) or not isinstance(
        options, dict
    ):
        raise ValueError(f"Invalid domain: {name}")
    include = patterns(options.get("include", []))
    if not include or options.keys() - {
        "include",
        "exclude",
        "files",
        "catalogs",
        "metadata",
        "runtime",
        "lookup",
        "languages",
    }:
        raise ValueError(f"Expected include and catalog patterns for {name}")
    runtime = options.get("runtime")
    if runtime is not None and (
        not isinstance(runtime, str)
        or not runtime
        or Path(runtime).is_absolute()
        or ".." in Path(runtime).parts
    ):
        raise ValueError(f"Invalid domain runtime: {runtime}")
    return Domain(
        include,
        patterns(options.get("exclude", [])),
        catalog_patterns(options),
        runtime,
    )


def project_config(project: ProjectContext) -> Configuration:
    settings = project.qgsmith_settings
    raw = settings.get("i18n", {})
    if not isinstance(raw, dict):
        if "translations" not in settings:
            raise ValueError("Expected i18n settings table")
        raw = {}
    options = dict(raw)
    base = project.source_root.relative_to(project.root)
    groups = options.get("domains", {})
    main = "plugin" if groups else ""
    if isinstance(groups, dict) and any(
        isinstance(v, dict) and "root" in v for v in groups.values()
    ):
        tree = _DomainTree(base, groups)
        tree.expand(options)
        main = tree.main
    elif not groups and ("languages" in options or "lookup" in options):
        default_files(options, base)
    if "translations" in settings:
        raise ValueError(
            "Move [tool.qgsmith.translations] to [tool.qgsmith.i18n] "
            "and rename ts-files to files"
        )
    return _ProjectSettings(options, main).parse()


def domain_for(path: str, domains: dict[str, Domain]) -> str | None:
    """Return the unique domain that includes a project-relative source."""
    owners = [
        name
        for name, group in domains.items()
        if matches(path, group.include) and not matches(path, group.exclude)
    ]
    if len(owners) > 1:
        raise ValueError(f"Overlapping domains for {path}: {owners}")
    return owners[0] if owners else None


def default_files(options: dict, root: Path) -> None:
    if not options.keys() & {"files", "catalogs"}:
        options["files"] = [(root / "i18n/*.ts").as_posix()]


def target_languages(values: object) -> tuple[str, ...]:
    languages = patterns(values)
    for value in languages:
        if not _LANGUAGE.fullmatch(value):
            raise ValueError(f"Invalid target language: {value}")
    if len({v.lower().replace("-", "_") for v in languages}) != len(languages):
        raise ValueError("Duplicate target languages")
    return tuple(languages)


def patterns(values: object) -> list[str]:
    if not isinstance(values, list) or not all(
        isinstance(v, str)
        and v
        and not Path(v).is_absolute()
        and ".." not in Path(v).parts
        for v in values
    ):
        raise ValueError("Expected a list of relative project paths")
    return [str(value) for value in values]


class _DomainTree:
    """Expand nested domain roots without mutating the project's TOML."""

    def __init__(self, base: Path, groups: dict):
        if not all(
            isinstance(v, dict) and "root" in v for v in groups.values()
        ):
            raise ValueError(
                "Use root for every domain or use explicit include patterns"
            )
        self.groups = {name: dict(group) for name, group in groups.items()}
        self.roots = {
            name: Path(patterns([group.pop("root")])[0])
            for name, group in self.groups.items()
        }
        paths = self.roots.values()
        if len(set(paths)) != len(paths) or any(
            not p.is_relative_to(base) or any(c in str(p) for c in "*?[")
            for p in paths
        ):
            raise ValueError("Expected distinct domain roots inside plugin")
        if base not in paths:
            if "plugin" in self.groups:
                raise ValueError("Reserved implicit plugin domain")
            self.roots["plugin"] = base
            self.groups["plugin"] = {}
        self.main = next(k for k, p in self.roots.items() if p == base)

    def expand(self, options: dict) -> None:
        """Replace shorthand on a private copy of the project options."""
        expanded = {k: dict(v) for k, v in self.groups.items()}
        main = expanded[self.main]
        for key in ("metadata", "lookup", "files", "catalogs"):
            if key in options:
                if key in main:
                    raise ValueError(f"Duplicate plugin setting: {key}")
                main[key] = options.pop(key)
        for name, group in expanded.items():
            self._configure(group, self.roots[name])
        options["domains"] = expanded

    def _configure(self, group: dict, root: Path) -> None:
        if "include" in group:
            raise ValueError("Choose domain root or include")
        group["include"] = [(root / "**").as_posix()]
        group["exclude"] = patterns(group.get("exclude", [])) + [
            (p / "**").as_posix()
            for p in self.roots.values()
            if p != root and p.is_relative_to(root)
        ]
        default_files(group, root)
        if isinstance(group.get("runtime"), bool) and group.pop("runtime"):
            group["runtime"] = (root / "i18n").as_posix()


@dataclass(frozen=True)
class _ProjectSettings:
    """Resolve language inheritance and exclusive plugin metadata ownership."""

    options: dict
    main: str

    _allowed = {
        "source-language",
        "lookup",
        "languages",
        "functions",
        "include",
        "exclude",
        "files",
        "catalogs",
        "domains",
        "release",
        "locations",
        "metadata",
    }

    def parse(self) -> Configuration:
        options = self.options
        unknown = options.keys() - self._allowed
        if unknown:
            names = ", ".join(sorted(unknown))
            raise ValueError(f"Unknown i18n setting: {names}")
        language = validate_source_language(
            options.get("source-language", "en")
        )
        locations = options.get("locations")
        if locations not in (None, "absolute", "relative", "none"):
            raise ValueError("Expected locations: absolute, relative or none")
        domains = self._domains()
        owner = self._inherit(domains)
        return Configuration(
            language,
            patterns(options.get("include", [])),
            patterns(options.get("exclude", [])),
            self._contracts(),
            domains,
            owner,
            self._coverage(),
            locations,
            "source-language" in options,
        )

    def _coverage(self) -> dict[str, int]:
        release = self.options.get("release", {})
        if not isinstance(release, dict) or release.keys() - {"coverage"}:
            raise ValueError("Expected an i18n.release.coverage table")
        thresholds = release.get("coverage", {})
        if not isinstance(thresholds, dict):
            raise ValueError("Expected coverage by language")
        result = {}
        for language, value in thresholds.items():
            name = locale(language)
            if not name or name in result:
                reason = "Invalid or duplicate release language"
                raise ValueError(f"{reason}: {name}")
            integer = isinstance(value, int) and not isinstance(value, bool)
            if not integer or not 0 <= value <= 100:
                reason = "Expected integer coverage 0..100"
                raise ValueError(f"{reason} for {name}")
            result[name] = value
        return result

    def _contracts(self) -> dict[str, Contract]:
        values = self.options.get("functions", [])
        if not isinstance(values, list):
            raise ValueError("Expected a list of i18n functions")
        rules = {}
        for rule in values:
            function = _FunctionRule(rule)
            if function.name in rules:
                raise ValueError("Invalid or duplicate function name")
            rules[function.name] = function.contract()
        return rules

    def _domains(self) -> dict[str, Domain]:
        groups = self.options.get("domains", {})
        if not isinstance(groups, dict):
            raise ValueError("Expected named i18n domains")
        if not groups:
            return {"": Domain([], [], catalog_patterns(self.options))}
        if self.options.keys() & {"files", "catalogs", "lookup"}:
            raise ValueError("Assign all catalogs to named domains")
        return {k: domain(k, v) for k, v in sorted(groups.items())}

    def _inherit(self, domains: dict[str, Domain]) -> str | None:
        if self.options.get("domains") and "metadata" in self.options:
            raise ValueError("Set metadata inside the plugin's i18n domain")
        owner = None
        groups = self.options.get("domains") or {"": self.options}
        default = list(target_languages(self.options.get("languages", [])))
        for name, group in groups.items():
            languages = target_languages(group.get("languages", default))
            domains[name] = replace(domains[name], languages=languages)
            enabled = group.get("metadata", False)
            if not isinstance(enabled, bool):
                raise ValueError("Expected a boolean for metadata")
            if enabled:
                if owner is not None:
                    raise ValueError("Only one domain can own plugin metadata")
                owner = name
        if owner is None:
            if self.main not in groups or "metadata" in groups[self.main]:
                return None
            return self.main if domains[self.main].supports_metadata else None
        if domains[owner].catalogs and not domains[owner].supports_metadata:
            raise ValueError("Plugin metadata requires text lookup")
        return owner


class _FunctionRule:
    """Resolve a configured translation signature to distinct slots."""

    _allowed = {
        "name",
        "context",
        "context-argument",
        "source-argument",
        "id-argument",
        "count-argument",
        "disambiguation-argument",
        "numerus",
    }

    def __init__(self, rule: object):
        if not isinstance(rule, dict) or rule.keys() - self._allowed:
            raise ValueError("Unknown i18n function option")
        name = rule.get("name")
        if not isinstance(name, str) or not all(
            s.isidentifier() for s in name.split(".")
        ):
            raise ValueError("Invalid or duplicate function name")
        self.name = name
        self.rule = rule
        self.by_id = "id-argument" in rule
        self.fixed = "context" in rule or self.by_id

    def contract(self) -> Contract:
        rule = self.rule
        if self.by_id and rule.keys() & {
            "context",
            "source-argument",
            "context-argument",
            "disambiguation-argument",
        }:
            raise ValueError(f"Incompatible ID rule: {self.name}")
        context = rule.get(
            "context", "" if self.by_id else rule.get("context-argument")
        )
        default = 0 if self.fixed else 1 if context == 0 else None
        source = rule.get(
            "id-argument" if self.by_id else "source-argument", default
        )
        if (
            self.fixed == ("context-argument" in rule)
            or not isinstance(context, (int, str))
            or not isinstance(source, int)
            or (self.fixed and not isinstance(context, str))
            or (self.fixed and not context and not self.by_id)
            or not isinstance(rule.get("numerus", False), bool)
            or context == source
            or not self._distinct(context, source)
        ):
            raise ValueError(
                f"Invalid context or argument indexes for {self.name}"
            )
        return Contract(
            context,
            source,
            rule.get("disambiguation-argument"),
            rule.get("count-argument"),
            rule.get("numerus"),
            self.by_id,
        )

    def _distinct(self, context: str | int, source: int) -> bool:
        indexes = [source] if self.fixed else [context, source]
        indexes.extend(
            self.rule[k]
            for k in ("count-argument", "disambiguation-argument")
            if k in self.rule
        )
        return all(
            isinstance(i, int) and not isinstance(i, bool) and i >= 0
            for i in indexes
        ) and len(set(indexes)) == len(indexes)
