# SPDX-License-Identifier: GPL-2.0-or-later

"""Translate NextGIS setup.py settings without importing the plugin."""

import ast
from glob import has_magic
from pathlib import Path

from qgsmith.features.project.paths import output_path, relative_path

_KEYS = {
    "forms": {"ui-files", "target-prefix", "target-suffix"},
    "resources": {"qrc-files", "target-prefix", "target-suffix"},
    "translations": {"ts-files", "exclude-files", "no-obsolete"},
}


def is_builder(raw: bytes | None) -> bool:
    """Recognize the mapping methods of the standalone NextGIS builder."""
    if not raw or b"QgisPluginBuilder" not in raw:
        return False
    try:
        nodes = ast.parse(raw).body
    except (SyntaxError, ValueError):
        return False
    required = {
        "__create_build_mapping",
        "__create_metadata_mapping",
        "__create_data_mapping",
        "__create_forms_mapping",
        "__create_resources_mapping",
        "__create_translations_mapping",
    }
    for node in nodes:
        if isinstance(node, ast.ClassDef) and node.name == "QgisPluginBuilder":
            return required <= {
                f.name for f in node.body if isinstance(f, ast.FunctionDef)
            }
    return False


def _patterns(values: object, key: str) -> list[str]:
    if not isinstance(values, list):
        raise ValueError(f"Expected a list for {key}")
    return [relative_path(item, key).as_posix() for item in values]


class NextgisSetup:
    """Collect old keys separately from current qgsmith settings."""

    def __init__(self, tool: dict):
        self.previous = tool.get("qgspb", {})
        self.current = tool.get("qgsmith", {})
        if not isinstance(self.previous, dict) or not isinstance(
            self.current, dict
        ):
            raise ValueError("Expected NextGIS settings tables")
        self.replaced: list[str] = []
        self.warnings: list[str] = []

    def review_builder(self, raw: bytes, settings: dict, tool: dict) -> bool:
        """Keep the old builder when it performs unported delivery steps."""
        functions = {
            node.name
            for node in ast.walk(ast.parse(raw))
            if isinstance(node, ast.FunctionDef)
        }
        forms = settings.get("forms", {})
        if forms.get("compile") and b"pyuic5" in raw:
            forms["compiler"] = "pyuic5"
        if "fix_ui" in functions:
            self.warnings.append(
                "setup.py --fix-ui: pyuic5 adapts scoped enums during "
                "generation. Set forms.fix-ui = true to adapt runtime "
                ".ui files for PyQt5 without changing the originals."
            )
        if "__create_vscode_tasks" in functions:
            self.warnings.append(
                "Review VS Code tasks.json and .env before retiring setup.py; "
                "qgsmith does not generate them."
            )
        missing = []
        if "update_git_submodules" in functions:
            missing.append("initializing missing Git submodules")
        if "remove_commit_hashes" in functions:
            missing.append("removing commit_hash from packaged JSON")
        if "__create_bandit_config" in functions and tool.get("bandit"):
            missing.append("generating .bandit in the ZIP")
        if missing:
            self.warnings.append(
                "Cleanup unavailable: setup.py handles "
                + ", ".join(missing)
                + ". Review these steps before switching builds."
            )
        return bool(missing)

    @property
    def detected(self) -> bool:
        return bool(
            self.previous
            or "package-data" in self.current
            or "translations" in self.current
            or any(
                isinstance(self.current.get(key), dict)
                and self.current[key].keys() & keys
                for key, keys in _KEYS.items()
            )
        )

    def convert(self, source: Path) -> dict:
        """Replace only consumed legacy keys on the in-memory TOML document."""
        unknown = (
            self.previous.keys()
            - _KEYS.keys()
            - {"package-data", "exclude-files"}
        )
        if unknown:
            raise ValueError(
                "Review unsupported tool.qgspb keys: "
                + ", ".join(sorted(unknown))
            )
        settings = {}
        files = self._data(source)
        forms = self._section("forms")
        if forms:
            compile_enabled = forms.get("compile", False)
            if not isinstance(compile_enabled, bool):
                raise ValueError("forms.compile must be a boolean")
            if compile_enabled:
                settings["forms"] = self._generator(forms, "ui-files")
                settings["forms"]["compile"] = True
            else:
                # Some setup.py projects also listed XML assets in ui-files.
                ui = []
                for pattern in _patterns(
                    forms.get("ui-files", []), "ui-files"
                ):
                    if pattern.lower().endswith(".ui"):
                        ui.append(pattern)
                    else:
                        files.append(self._copy(source, Path(pattern)))
                settings["forms"] = {"files": ui, "compile": False}
        resources = self._section("resources")
        if resources:
            settings["resources"] = self._generator(resources, "qrc-files")
        if files:
            settings["build"] = {"files": files}
        translations = self._section("translations")
        if translations:
            if self.current.get("i18n", {}).get("domains"):
                raise ValueError(
                    "Assign legacy translations to named i18n domains manually"
                )
            settings["i18n"] = self._translations(translations)
        if "exclude-files" in self.previous:
            settings["exclude-files"] = _patterns(
                self.previous["exclude-files"], "exclude-files"
            )
        return {"tool": {"qgsmith": settings}}

    def _section(self, name: str) -> dict:
        section = self.current.get(name, {})
        previous = self.previous.get(name, {})
        if not isinstance(section, dict) or not isinstance(previous, dict):
            raise ValueError(f"Expected a table for {name}")
        keys = _KEYS[name]
        legacy_keys = keys | {"compile"} if name == "forms" else keys
        if previous.keys() - legacy_keys:
            raise ValueError(f"Review unsupported tool.qgspb.{name} keys")
        result = dict(previous)
        current_keys = keys
        if name == "forms" and section.keys() & keys:
            current_keys = legacy_keys
        for key in sorted(section.keys() & current_keys):
            if key in result and result[key] != section[key]:
                raise ValueError(f"Conflicting NextGIS settings: {name}.{key}")
            result[key] = section.pop(key)
            self.replaced.append(f"tool.qgsmith.{name}.{key}")
        if name in self.current and not section:
            del self.current[name]
        if name == "translations" and section:
            raise ValueError(
                "Review unsupported tool.qgsmith.translations keys"
            )
        return result

    def _data(self, source: Path) -> list[dict[str, str]]:
        if not all(
            isinstance(t.get("package-data", {}), dict)
            for t in (self.previous, self.current)
        ):
            raise ValueError("Expected a package-data table")
        packages = dict(self.previous.get("package-data", {}))
        if "package-data" in self.current:
            for key, values in self.current.pop("package-data").items():
                if key in packages and packages[key] != values:
                    raise ValueError(f"Conflicting package-data: {key}")
                packages[key] = values
            self.replaced.append("tool.qgsmith.package-data")
        files = []
        for package, values in packages.items():
            parts = package.split(".")
            if parts[0] != source.name or not all(parts):
                raise ValueError(f"Package outside plugin source: {package}")
            folder = source.joinpath(*parts[1:])
            for pattern in _patterns(values, "package-data"):
                # setup.py used rglob even for unqualified filenames.
                recursive = (
                    pattern if pattern.startswith("**/") else "**/" + pattern
                )
                files.append(self._copy(source, folder / recursive))
        return files

    def _copy(self, source: Path, pattern: Path) -> dict[str, str]:
        relative = relative_path(pattern.as_posix(), "source").relative_to(
            source
        )
        target = Path()
        for part in relative.parts:
            if has_magic(part):
                break
            target /= part
        return {"source": pattern.as_posix(), "target": target.as_posix()}

    def _generator(self, section: dict, key: str) -> dict:
        prefix = section.get("target-prefix", "")
        suffix = section.get("target-suffix", "")
        filename = f"{prefix}{{stem}}{suffix}.py"
        output_path(filename, "filename")
        return {
            "files": _patterns(section.get(key, []), key),
            "filename": filename,
        }

    def _translations(self, section: dict) -> dict:
        result = {
            "files": _patterns(section.get("ts-files", []), "ts-files"),
            "metadata": False,
        }
        if "exclude-files" in section:
            result["exclude"] = _patterns(
                section["exclude-files"], "exclude-files"
            )
        if section.get("no-obsolete"):
            self.warnings.append(
                "Use `qgsmith i18n update --no-obsolete` to prune "
                "translations."
            )
        return result
