# SPDX-License-Identifier: GPL-2.0-or-later

"""Prepare additive project edits and separately confirmed source cleanup."""

import re
from collections.abc import MutableMapping
from configparser import ConfigParser
from dataclasses import dataclass, field
from enum import Enum
from glob import escape
from pathlib import Path

import tomlkit

from qgsmith.features.build.builder import PluginBuilder
from qgsmith.features.build.metadata import FLAGS, MetadataRenderer
from qgsmith.features.forms.compiler import form_targets
from qgsmith.features.i18n.catalogs.project import analyze
from qgsmith.features.project.context import (
    ProjectContext,
    validate_package_name,
)
from qgsmith.features.project.metadata import MetadataError
from qgsmith.features.project.paths import output_path
from qgsmith.features.resources.compiler import collections
from qgsmith.infrastructure.filesystem.atomic import Replacement, commit_files

from .metadata import _read_fields, parse_metadata
from .nextgis_setup import NextgisSetup, is_builder
from .pb_tool import package_name, parse_pb_tool
from .qgis_ci import CONFIG_FILES, parse_qgis_ci

PB_FIELDS = {
    "commitSha1": "{git.commit}",
    "commitNumber": "{git.count}",
    "dateTime": "{build.datetime:%Y-%m-%dT%H:%M:%SZ}",
}


class Source(str, Enum):
    nextgis = "nextgis-setup"
    metadata = "metadata"
    pb_tool = "pb_tool"
    ci = "qgis-plugin-ci"
    yaml = ".qgis-plugin-ci"
    ini = "setup.cfg"
    toml = "pyproject.toml"


def _read(path: Path) -> bytes | None:
    if path.is_symlink() or path.resolve() != path:
        raise ValueError(f"Refusing linked migration input: {path}")
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError(f"Expected a regular file: {path}")
    return path.read_bytes()


def _section(table: dict, key: str) -> dict:
    value = table.get(key, {})
    if not isinstance(value, dict):
        raise ValueError(f"Expected a table for {key}")
    return value


@dataclass
class MigrationPlan:
    """Keep the preview and publication bound to the same input bytes."""

    root: Path
    original: bytes | None
    inputs: dict[Path, bytes] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    additions: dict = field(default_factory=dict)
    document: tomlkit.TOMLDocument = field(init=False)
    cleanup_blocked: bool = False
    replaced: list[str] = field(default_factory=list)
    legacy_table: str | None = None

    def __post_init__(self) -> None:
        self.document = tomlkit.parse(
            (self.original or b"").decode("utf-8-sig")
        )

    @property
    def target(self) -> Path:
        return self.root / "pyproject.toml"

    def merge(self, fields: dict) -> None:
        """Keep existing values, including arrays and dynamic fields."""
        self._merge(self.document, fields, self.additions, "")

    def append_entries(
        self, section: str | None, key: str, values: list
    ) -> None:
        """Record just the new entries in the preview of a list extension."""
        dest = self.document["tool"]["qgsmith"]
        if section:
            dest = dest[section]
        entries = [item for item in values if item not in dest[key]]
        if entries:
            dest[key].extend(entries)
            changes = self.additions.setdefault("tool", {}).setdefault(
                "qgsmith", {}
            )
            if section:
                changes = changes.setdefault(section, {})
            changes[key] = entries

    def _merge(
        self, dest: MutableMapping, fields: dict, changes: dict, prefix: str
    ) -> None:
        for key, value in fields.items():
            name = prefix + key
            if prefix == "project." and key in dest.get("dynamic", []):
                self.warnings.append(f"Kept dynamic {name}.")
            elif key not in dest:
                dest[key] = value
                changes[key] = value
            elif isinstance(value, dict) and isinstance(dest[key], dict):
                self._merge_section(dest[key], value, changes, key, name)
            elif dest[key] != value:
                self.warnings.append(f"Kept existing {name}.")

    def _merge_section(
        self,
        dest: MutableMapping,
        value: dict,
        changes: dict,
        key: str,
        name: str,
    ) -> None:
        nested = changes.get(key, {})
        self._merge(dest, value, nested, name + ".")
        if nested:
            changes[key] = nested

    @property
    def data(self) -> bytes:
        if (
            not self.additions
            and not self.replaced
            and self.original is not None
        ):
            return self.original
        encoded = self.document.as_string().encode()
        tomlkit.parse(encoded.decode())
        return encoded

    def apply(self) -> None:
        guards = [
            Replacement(path, raw, raw)
            for path, raw in self.inputs.items()
            if path != self.target
        ]
        commit_files(
            [*guards, Replacement(self.target, self.original, self.data)]
        )

    def cleanup(self) -> None:
        """Verify the published project before removing confirmed inputs."""
        if self.cleanup_blocked:
            raise ValueError("Resolve incomplete metadata before cleanup")
        project = Replacement(self.target, self.data, self.data)
        if self.legacy_table:
            doc = tomlkit.parse(self.data.decode("utf-8-sig"))
            del doc["tool"][self.legacy_table]
            project = Replacement(
                self.target, self.data, doc.as_string().encode()
            )
        edits = []
        remove = []
        for path, raw in self.inputs.items():
            if path == self.target:
                continue
            elif path.name == "setup.cfg":
                edits.append(Replacement(path, raw, _without_ci(raw)))
            else:
                remove.append(Replacement(path, raw, raw))
        commit_files([project, *edits, *remove])
        for guard in remove:
            guard.verify()
            guard.target.unlink()


def _without_ci(raw: bytes) -> bytes:
    """Keep unrelated INI sections verbatim, including comments and case."""
    text = raw.decode("utf-8-sig")
    section = re.compile(r"(?m)^\[qgis-plugin-ci\][ \t]*\r?$")
    start = section.search(text)
    if not start:
        raise ValueError(
            "Cannot safely remove [qgis-plugin-ci] from setup.cfg"
        )
    following = re.compile(r"(?m)^[ \t]*\[").search(text, start.end())
    end = following.start() if following else len(text)
    comments = "".join(
        line
        for line in text[start.end() : end].splitlines(keepends=True)
        if line.lstrip().startswith(("#", ";"))
    )
    return (text[: start.start()] + comments + text[end:]).encode()


class ProjectMigration:
    """Detect legacy inputs at one root and plan a single plugin migration."""

    def __init__(self, root: Path):
        self.root = root.resolve(strict=True)
        if not self.root.is_dir():
            raise ValueError(f"Expected a project directory: {root}")
        self.files = {}
        for name in {*CONFIG_FILES, "pb_tool.cfg", "pyproject.toml"}:
            raw = _read(self.root / name)
            if raw is not None:
                self.files[name] = raw
        self.original = self.files.get("pyproject.toml")
        self.builder = _read(self.root / "setup.py")

    def choices(self) -> list[Source]:
        choices = []
        if "pb_tool.cfg" in self.files:
            choices.append(Source.pb_tool)
        setup = self.files.get("setup.cfg", b"").decode("utf-8-sig")
        doc = tomlkit.parse((self.original or b"").decode("utf-8-sig"))
        if NextgisSetup(_section(doc, "tool")).detected or is_builder(
            self.builder
        ):
            choices.append(Source.nextgis)
        if ".qgis-plugin-ci" in self.files:
            choices.append(Source.yaml)
        if "qgis-plugin-ci" in _section(doc, "tool"):
            choices.append(Source.toml)
        if re.search(r"(?m)^\s*\[qgis-plugin-ci\]", setup):
            choices.append(Source.ini)
        return choices or [Source.metadata]

    def prepare(
        self, source: Source, package: Path | None = None
    ) -> MigrationPlan:
        plan = MigrationPlan(self.root, self.original)
        settings = _section(_section(plan.document, "tool"), "qgsmith")
        existing = _section(settings, "build").get("source")
        project = _section(plan.document, "project")
        i18n = _section(settings, "i18n")
        config, name = self._config(source, plan, i18n.get("source-language"))
        ci_source = (
            config.get("tool", {})
            .get("qgsmith", {})
            .get("build", {})
            .get("source")
        )
        if existing and ci_source and Path(existing) != Path(ci_source):
            raise ValueError(
                "Existing build.source conflicts with plugin_path"
            )
        if source == Source.nextgis and not existing and project.get("name"):
            module = Path(validate_package_name(project["name"]))
            for src in (Path("src") / module, module):
                if (self.root / src).is_dir():
                    existing = src.as_posix()
                    break
        folder = self._folder(
            package, existing or ci_source, name or project.get("name")
        )
        relative = folder.relative_to(self.root).as_posix()
        if source == Source.nextgis:
            config = self._nextgis(plan, Path(relative))
        if source == Source.pb_tool:
            config, warnings = parse_pb_tool(
                self.files["pb_tool.cfg"].decode("utf-8-sig"),
                relative,
                root=self.root,
            )
            plan.warnings.extend(warnings)
            imported = config["tool"]["qgsmith"]
            if i18n.get("domains") and "i18n" in imported:
                del imported["i18n"]
                plan.warnings.append(
                    "Assign pb_tool locales to existing i18n domains manually."
                )
                plan.cleanup_blocked = True
        inferred = re.sub(r"[^A-Za-z0-9_]+", "_", folder.name)
        package_name_value = validate_package_name(
            project.get("name", name or inferred)
        )
        plan.merge(
            {
                "project": {"name": package_name_value},
                "tool": {"qgsmith": {"build": {"source": relative}}},
            }
        )
        metadata = folder / "metadata.txt"
        raw = _read(metadata)
        if raw is not None:
            fields, warnings = parse_metadata(
                raw.decode("utf-8-sig"),
                relative,
                ci=source.value in CONFIG_FILES or source == Source.ci,
            )
            plan.inputs[metadata] = raw
            plan.warnings.extend(warnings)
            extra = (
                fields["tool"]["qgsmith"].get("metadata", {}).get("extra", {})
            )
            existing_extra = _section(_section(settings, "metadata"), "extra")
            known = {key.lower() for key in existing_extra}
            if source == Source.pb_tool:
                known.update(k.lower() for k in PB_FIELDS)
            for key in list(extra):
                if key.lower() in known:
                    del extra[key]
            plan.merge(fields)
        elif source == Source.metadata:
            if not (settings and existing and self.original):
                raise ValueError(f"No metadata.txt found in {folder}")
            plan.inputs[plan.target] = self.original
        if source == Source.pb_tool:
            existing_extra = _section(_section(settings, "metadata"), "extra")
            known = {key.lower() for key in existing_extra}
            imported["metadata"] = {
                "extra": {
                    key: value
                    for key, value in PB_FIELDS.items()
                    if key.lower() not in known
                }
            }
            self._merge_pb_lists(plan, imported)
        before = len(plan.warnings)
        plan.merge(config)
        if source == Source.pb_tool and len(plan.warnings) > before:
            plan.warnings.append(
                "Cleanup unavailable: resolve conflicting pb_tool settings."
            )
            plan.cleanup_blocked = True
        if source == Source.nextgis and len(plan.warnings) > before:
            raise ValueError(
                "Conflicting NextGIS settings: "
                + ", ".join(plan.warnings[before:])
            )
        self._validate(plan, folder, package_name_value, source)
        return plan

    @staticmethod
    def _merge_pb_lists(plan: MigrationPlan, imported: dict) -> None:
        """Append missing entries without replacing the user's arrays."""
        current = plan.document["tool"]["qgsmith"]
        forms = _section(current, "forms")
        if forms.get("files") and "forms" in imported:
            _preserve_form_defaults(forms, imported["forms"])
        resources = _section(current, "resources")
        if resources.get("files") and "resources" in imported:
            if (
                resources.get("filename", "{stem}_rc.py")
                != imported["resources"]["filename"]
            ):
                raise ValueError(
                    "Existing resources.filename conflicts with pb_tool; "
                    "review generated module names before migration"
                )
        for section in ("build", "forms", "resources", "i18n", None):
            dest = _section(current, section) if section else current
            values = imported.get(section, {}) if section else imported
            key = "files" if section else "exclude-files"
            if isinstance(dest.get(key), list) and key in values:
                plan.append_entries(section, key, values.pop(key))

    def _nextgis(self, plan: MigrationPlan, source: Path) -> dict:
        legacy = NextgisSetup(_section(plan.document, "tool"))
        recognized = is_builder(self.builder)
        if not legacy.detected and not recognized:
            raise ValueError("No NextGIS setup configuration found")
        if self.original is not None:
            plan.inputs[plan.target] = self.original
        if legacy.previous:
            plan.legacy_table = "qgspb"
        fields = legacy.convert(source)
        if recognized and self.builder is not None:
            plan.inputs[self.root / "setup.py"] = self.builder
            if legacy.review_builder(
                self.builder,
                fields["tool"]["qgsmith"],
                _section(plan.document, "tool"),
            ):
                plan.cleanup_blocked = True
        icon = legacy.current.get("icon")
        if isinstance(icon, str):
            relative = output_path(icon, "icon")
            if (
                not (self.root / relative).exists()
                and (self.root / source / relative).is_file()
            ):
                del legacy.current["icon"]
                fields["tool"]["qgsmith"]["icon"] = (
                    source / relative
                ).as_posix()
                legacy.replaced.append("tool.qgsmith.icon")
        plan.replaced = legacy.replaced
        plan.warnings.extend(legacy.warnings)
        return fields

    def _config(
        self, source: Source, plan: MigrationPlan, source_language: str | None
    ) -> tuple[dict, str | None]:
        if source in (Source.metadata, Source.nextgis):
            return {}, None
        if source == Source.pb_tool:
            if "pb_tool.cfg" not in self.files:
                raise ValueError("No pb_tool.cfg found")
            raw = self.files["pb_tool.cfg"]
            plan.inputs[self.root / "pb_tool.cfg"] = raw
            return {}, package_name(raw.decode("utf-8-sig"))
        if source == Source.ci:
            found = [
                item for item in self.choices() if item.value in CONFIG_FILES
            ]
            if len(found) > 1:
                raise ValueError(
                    "Multiple qgis-plugin-ci sources; use --from FILENAME"
                )
        files = {
            key: self.files[key].decode("utf-8-sig")
            for key in CONFIG_FILES
            if key in self.files and source in (Source.ci, Source(key))
        }
        config, warnings, used = parse_qgis_ci(
            files, source_language=source_language
        )
        if not used:
            raise ValueError("No qgis-plugin-ci configuration found")
        plan.warnings.extend(warnings)
        for key in used:
            plan.inputs[self.root / key] = self.files[key]
        if "pyproject.toml" in used:
            plan.legacy_table = "qgis-plugin-ci"
        return config, config.get("project", {}).get("name")

    def _folder(
        self, package: Path | None, configured: str | None, name: str | None
    ) -> Path:
        if package is not None:
            folder = package.resolve(strict=True)
            if not folder.is_relative_to(self.root) or not folder.is_dir():
                raise ValueError(
                    "Select a plugin directory inside the project"
                )
            if configured and folder != self.root / output_path(
                configured, "source"
            ):
                raise ValueError(
                    "Selected source conflicts with configured plugin path"
                )
            return folder
        if configured:
            folder = self.root / output_path(configured, "source")
            if folder.resolve() != folder or not folder.is_dir():
                raise ValueError("Invalid configured plugin directory")
            return folder
        if name:
            validate_package_name(name)
        candidates = [self.root]
        if name:
            candidates.extend((self.root / name, self.root / "src" / name))
        matches = [p for p in candidates if (p / "metadata.txt").is_file()]
        if len(matches) > 1:
            raise ValueError(
                "Multiple metadata.txt files; specify --source PATH"
            )
        if matches:
            return matches[0]
        paths = [
            p.parent
            for pattern in ("*/metadata.txt", "src/*/metadata.txt")
            for p in self.root.glob(pattern)
            if p.parts[len(self.root.parts)]
            not in ("build", "dist", ".qgsmith", ".git")
        ]
        if len(paths) > 1:
            raise ValueError(
                "Multiple metadata.txt files; specify --source PATH"
            )
        return paths[0] if paths else self.root

    @staticmethod
    def _legacy_outputs(plan: MigrationPlan, project: ProjectContext) -> None:
        """Exclude only recognized generated modules at planned Qt targets."""
        targets = {
            path: b"UI code generator"
            for path, _ in form_targets(project)
            if path.suffix == ".py"
        }
        targets.update(
            {
                item.target: b"The Resource Compiler for PyQt"
                for item in collections(project)
            }
        )
        excluded = []
        for path, marker in sorted(targets.items()):
            module = project.source_root / path
            if _generated_module(module, marker):
                excluded.append(
                    escape(module.relative_to(project.root).as_posix())
                )
        existing = project.source_exclusions()
        added = [name for name in excluded if name not in existing]
        if not added:
            return
        if "exclude-files" in project.qgsmith_settings:
            plan.append_entries(None, "exclude-files", added)
        else:
            plan.merge({"tool": {"qgsmith": {"exclude-files": added}}})
        project.qgsmith_settings["exclude-files"] = existing + added
        plan.warnings.append(
            "Excluded previously generated Qt modules: " + ", ".join(added)
        )

    def _validate(
        self, plan: MigrationPlan, folder: Path, name: str, source: Source
    ) -> None:
        data = tomlkit.parse(plan.data.decode("utf-8-sig")).unwrap()
        project = ProjectContext(
            self.root, name, folder, data["project"], data["tool"]["qgsmith"]
        )
        try:
            rendered = MetadataRenderer().render(
                project, warn=plan.warnings.append
            )
            raw = plan.inputs.get(folder / "metadata.txt")
            if raw is not None:
                ci = source.value in CONFIG_FILES or source == Source.ci
                _compare_metadata(
                    plan, raw.decode("utf-8-sig"), rendered, ci, source
                )
            if source == Source.nextgis:
                self._legacy_outputs(plan, project)
            builder = PluginBuilder(project)
            mapping, _, forms, resources = builder.component_targets()
            builder.check_entrypoint(mapping)
            analysis = analyze(project, catalog_action="compare")
            errors = [d for d in analysis.diagnostics if d.level != "warning"]
            if errors:
                codes = ", ".join(sorted({d.code for d in errors}))
                raise ValueError(
                    f"{len(errors)} translation errors ({codes}). "
                    f"Run `qgsmith i18n check`. First: {str(errors[0])[:200]}"
                )
            dependencies = builder.component_inputs(mapping, forms, resources)
            for path in plan.inputs:
                if path != plan.target and path in dependencies:
                    raise ValueError(f"Build still depends on {path.name}")
        except (ValueError, MetadataError, OSError) as error:
            plan.warnings.append(
                f"Cleanup unavailable; review project: {error}"
            )
            plan.cleanup_blocked = True


def _generated_module(module: Path, marker: bytes) -> bool:
    if not module.is_file() or module.resolve() != module:
        return False
    with module.open("rb") as stream:
        header = stream.read(512)
    return b"# WARNING" in header and any(
        line.startswith(b"# Created by:") and marker in line
        for line in header.splitlines()
    )


def _preserve_form_defaults(current: dict, imported: dict) -> None:
    """Scope pb_tool generation settings to the incoming forms only."""
    compile_ui = imported.pop("compile", True)
    filename = imported.pop("filename", None)
    overrides = imported.get("overrides", {})
    for path in imported["files"]:
        options = overrides.get(path, {})
        generate = options.get("compile", compile_ui)
        if generate != current.get("compile", True):
            options["compile"] = generate
        if generate and filename != current.get("filename"):
            options["filename"] = filename
        if options:
            overrides[path] = options
    if overrides:
        imported["overrides"] = overrides


def _compare_metadata(
    plan: MigrationPlan, original: str, rendered: str, ci: bool, source: Source
) -> None:
    """Protect meaningful input values while allowing generated defaults."""
    before, warnings = _read_fields(original, ci)
    after, _ = _read_fields(rendered, ci)
    if any(w.startswith("Skipped metadata section") for w in warnings):
        plan.cleanup_blocked = True
        plan.warnings.append("Cleanup unavailable: extra metadata sections.")
    # A missing experimental flag means a stable plugin to QGIS.
    before.setdefault("experimental", "false")
    generated = {key.lower(): value for key, value in after.items()}
    templates = (
        plan.document["tool"]["qgsmith"].get("metadata", {}).get("extra", {})
    )
    dynamic = {
        k.lower() for k, v in PB_FIELDS.items() if templates.get(k) == v
    }
    if source != Source.pb_tool:
        dynamic.clear()
    for key, value in before.items():
        actual = generated.get(key.lower())
        if key.lower() in dynamic and actual is not None:
            continue
        if _normalized(key, value) != _normalized(key, actual or ""):
            action = "changed" if actual is not None else "missing"
            plan.warnings.append(
                f"Cleanup unavailable: {key} {action} in generated "
                "metadata.txt."
            )
            plan.cleanup_blocked = True


def _normalized(key: str, value: str) -> object:
    field = key.partition("[")[0]
    if field in {"tags", "plugin_dependencies"}:
        return [v.strip() for v in value.split(",") if v.strip()]
    if field in {v.lower() for v in FLAGS.values()}:
        return ConfigParser.BOOLEAN_STATES.get(value.lower(), value)
    return value.strip()
