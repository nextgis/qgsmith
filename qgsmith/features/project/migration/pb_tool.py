# SPDX-License-Identifier: GPL-2.0-or-later

"""Translate pb_tool 3.6.0 configuration into qgsmith settings."""

from configparser import ConfigParser, Error
from fnmatch import fnmatch
from glob import escape
from keyword import iskeyword
from pathlib import Path

from qgsmith.features.project.context import validate_package_name
from qgsmith.features.project.paths import (
    output_path,
    reject_python_cache,
    relative_path,
)
from qgsmith.features.project.targets import TargetIndex

__all__ = ["package_name", "parse_pb_tool"]

_OPTIONS = {
    "plugin": {"name", "plugin_path"},
    "files": {
        "python_files",
        "main_dialog",
        "compiled_ui_files",
        "resource_files",
        "extras",
        "excluded_files",
        "extra_dirs",
        "locales",
    },
    "help": {"dir", "target"},
}


def package_name(text: str) -> str | None:
    """Return a safe [plugin].name for package discovery, if available."""
    try:
        return _package_name(_read(text))
    except (Error, ValueError):
        return None


def parse_pb_tool(
    text: str, source: str, *, root: Path | None = None
) -> tuple[dict, list[str]]:
    """Convert config text and optionally verify declared source paths.

    :param text: Contents of pb_tool.cfg as decoded text.
    :param source: POSIX path to the package from the project root, or '.'.
    :param root: Project root for checking inputs during migration.
    :return: Nested project and tool.qgsmith dicts and migration warnings.
        The caller sets build.source and supplies metadata from metadata.txt.
    :raises ValueError: If the config is invalid or contains unsafe paths.
    """
    try:
        config = _read(text)
        name = _package_name(config)
        migration = _Migration(config, output_path(source, "package source"))
        settings = migration.settings()
        if root is not None:
            migration.check_inputs(root)
    except Error as error:
        raise ValueError(f"Invalid pb_tool.cfg: {error}") from error
    tables = {"project": {"name": name}, "tool": {"qgsmith": settings}}
    return tables, migration.warnings


def _read(text: str) -> ConfigParser:
    config = ConfigParser()
    config.read_string(text.removeprefix("\ufeff"), source="pb_tool.cfg")
    return config


def _package_name(config: ConfigParser) -> str:
    name = config.get("plugin", "name", fallback="").strip()
    if not name:
        raise ValueError("pb_tool.cfg requires [plugin].name")
    return validate_package_name(name)


def _path(value: str, key: str) -> Path:
    path = output_path(value.replace("\\", "/"), key)
    if not path.parts:
        raise ValueError(f"{key} must name a file or subdirectory")
    return path


class _Migration:
    """Map paths and record behavior that the build cannot reproduce."""

    def __init__(self, config: ConfigParser, source: Path):
        self.config = config
        self.source = source
        self.warnings: list[str] = []
        self.exclusions = self._values("excluded_files")
        self.exclusion_paths = [
            relative_path(pattern.replace("\\", "/"), "[files].excluded_files")
            for pattern in self.exclusions
        ]

    def check_inputs(self, root: Path) -> None:
        folder = root / self.source
        for _, path in self._paths("extra_dirs"):
            directory = folder / path
            if directory.resolve() != directory or not directory.is_dir():
                raise ValueError(
                    f"Invalid [files].extra_dirs directory: {path}"
                )
        generated = {
            path.with_suffix(".py")
            for option in ("compiled_ui_files", "resource_files")
            for _, path in self._paths(option)
        }
        for value, path in self._paths("python_files"):
            if self._excluded(value) or path in generated:
                continue
            if not (folder / path).is_file():
                raise ValueError(f"Missing [files].python_files input: {path}")

    def settings(self) -> dict:
        settings: dict = {}
        targets = TargetIndex()
        generated: set[Path] = set()
        for option, section, suffix in (
            ("compiled_ui_files", "forms", ".ui"),
            ("resource_files", "resources", ".qrc"),
        ):
            files = self._modules(option, suffix, targets, generated)
            if files:
                settings[section] = {"files": files, "filename": "{stem}.py"}

        catalogs = self._catalogs()
        if catalogs:
            settings["i18n"] = {
                # qgsmith expands the {language} token before glob matching.
                "files": [
                    self._pattern(path).replace("{language}", "[{]language}")
                    for path in catalogs
                ],
                "metadata": False,
            }
            self.warnings.append(
                "[files].locales now build and ship with the plugin; review "
                "catalog languages, unfinished translations, and runtime "
                "loading."
            )

        build_files = self._build_files(generated, catalogs)
        dialogs = {
            path
            for value, path in self._paths("main_dialog")
            if path.suffix == ".ui" and not self._excluded(value)
        }
        if dialogs:
            copied = [self._pattern(path) for path in sorted(dialogs)]
            if "forms" in settings:
                forms = settings["forms"]
                if set(copied).intersection(forms["files"]):
                    raise ValueError(
                        "Same UI in main_dialog and compiled_ui_files"
                    )
                forms["files"] = copied + forms["files"]
                forms["overrides"] = {p: {"compile": False} for p in copied}
            else:
                settings["forms"] = {"files": copied, "compile": False}
            build_files = [
                item
                for item in build_files
                if Path(item["target"]) not in dialogs
            ]
        directories = list(
            dict.fromkeys(path for _, path in self._paths("extra_dirs"))
        )
        for directory in directories:
            path = (self.source / directory).as_posix()
            if escape(path) != path:
                raise ValueError(
                    f"Glob characters in [files].extra_dirs: {path}"
                )
            build_files.append(
                {"source": path + "/**/*", "target": directory.as_posix()}
            )
        if build_files:
            settings["build"] = {"files": build_files}
        exclusions = [self._pattern(path) for path in sorted(generated)]
        owned = {path.with_suffix(".qm") for path in catalogs}
        owned.update(dialogs)
        for directory in directories:
            exclusions.extend(self._directory_exclusions(directory, owned))
        if self.exclusions:
            exclusions.extend(
                self._pattern(path, literal=False)
                for path in self.exclusion_paths
                if path.parts
            )
            self.warnings.append(
                "Review [files].excluded_files: qgsmith applies patterns "
                "to project-relative source discovery and translation "
                "extraction; pb_tool also excludes by basename in copied "
                "directories."
            )
        if exclusions:
            settings["exclude-files"] = list(dict.fromkeys(exclusions))

        self._warn_unsupported()
        return settings

    def _directory_exclusions(
        self, directory: Path, owned: set[Path]
    ) -> list[str]:
        # copytree applies ignore patterns to basenames at every depth.
        prefix = self._pattern(directory) + "/**/"
        patterns = []
        for path in self.exclusion_paths:
            if len(path.parts) == 1:
                patterns.extend(
                    [prefix + path.name, prefix + path.name + "/**"]
                )
        patterns.extend(
            self._pattern(p)
            for p in sorted(owned)
            if p.is_relative_to(directory)
        )
        return patterns

    def _values(self, option: str) -> list[str]:
        return self.config.get("files", option, fallback="").split()

    def _paths(self, option: str) -> list[tuple[str, Path]]:
        return [
            (value, _path(value, f"[files].{option}"))
            for value in self._values(option)
        ]

    def _excluded(self, value: str) -> bool:
        return any(fnmatch(value, pattern) for pattern in self.exclusions)

    def _pattern(self, path: Path, *, literal: bool = True) -> str:
        if literal:
            return escape((self.source / path).as_posix())
        prefix = (
            escape(self.source.as_posix()) + "/" if self.source.parts else ""
        )
        return prefix + path.as_posix()

    def _modules(
        self,
        option: str,
        suffix: str,
        targets: TargetIndex,
        generated: set[Path],
    ) -> list[str]:
        files = []
        for path in dict.fromkeys(path for _, path in self._paths(option)):
            target = self._module_path(path, option, suffix)
            generated.add(target)
            if self._excluded(str(target)):
                self.warnings.append(
                    f"[files].{option}: skipped generation of excluded "
                    f"module {target.as_posix()}."
                )
                continue
            targets.add(target, path.as_posix(), repeat=True)
            files.append(self._pattern(path))
        if files:
            self.warnings.append(
                f"[files].{option}: qgsmith generates modules in staging "
                "and may rewrite Qt imports; review the plugin's imports "
                "and any previously generated source-tree modules."
            )
        return files

    def _module_path(self, path: Path, option: str, suffix: str) -> Path:
        target = path.with_suffix(".py")
        if (
            path.suffix != suffix
            or not target.stem.isidentifier()
            or iskeyword(target.stem)
            or target.stem == "__init__"
        ):
            raise ValueError(f"Unsupported [files].{option} input: {path}")
        reject_python_cache(target)
        return target

    def _catalogs(self) -> list[Path]:
        catalogs = []
        for _, path in self._paths("locales"):
            catalog = Path("i18n") / path.with_suffix(".ts")
            reject_python_cache(catalog)
            qm = catalog.with_suffix(".qm")
            if self._excluded(qm.name) or self._excluded(qm.as_posix()):
                self.warnings.append(
                    f"[files].locales: skipped {catalog.as_posix()} because "
                    f"its {qm.suffix} output is excluded from delivery."
                )
                continue
            catalogs.append(catalog)
        return list(dict.fromkeys(catalogs))

    def _build_files(
        self, generated: set[Path], catalogs: list[Path]
    ) -> list[dict[str, str]]:
        files = []
        owned = generated | {path.with_suffix(".qm") for path in catalogs}
        if self.config.has_option("files", "python_files"):
            self.warnings.append(
                "qgsmith discovers Python files recursively; review the "
                "payload against the [files].python_files allowlist."
            )
        for option in ("python_files", "main_dialog", "extras"):
            for value, path in self._paths(option):
                if self._excluded(value) or path in owned:
                    continue
                if path == Path("metadata.txt"):
                    continue  # qgsmith renders this from migrated metadata.
                if path.suffix == ".py":
                    continue  # qgsmith discovers these in the package.
                files.append(path)
        return [
            {
                "source": (self.source / path).as_posix(),
                "target": path.as_posix(),
            }
            for path in dict.fromkeys(files)
        ]

    def _warn_unsupported(self) -> None:
        if self.config.get("plugin", "plugin_path", fallback="").strip():
            self.warnings.append(
                "[plugin].plugin_path was not migrated; select a QGIS profile "
                "with qgsmith project setup."
            )
        help_paths = [
            self.config.get("help", option, fallback="").strip()
            for option in ("dir", "target")
        ]
        for option, value in zip(("dir", "target"), help_paths, strict=True):
            if value:
                _path(value, f"[help].{option}")
        if any(help_paths):
            self.warnings.append(
                "[help] Sphinx build and directory mapping were not migrated; "
                "build help separately and enumerate needed output files."
            )
        for section in self.config.sections():
            if section not in _OPTIONS:
                self.warnings.append(f"Unknown [{section}] section ignored.")
                continue
            unknown = set(self.config[section]) - _OPTIONS[section]
            unknown -= self.config.defaults().keys()
            for option in sorted(unknown):
                self.warnings.append(f"Unknown [{section}].{option} ignored.")
