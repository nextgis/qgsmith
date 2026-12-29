# SPDX-License-Identifier: GPL-2.0-or-later

"""Expand metadata values without evaluating expressions."""

import logging
import os
import re
import subprocess
from collections.abc import Callable
from datetime import datetime, timezone
from functools import cached_property, lru_cache
from string import Formatter

from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.metadata import MetadataError, single_line

_GIT = {
    "git.commit": ("rev-parse", "--verify", "HEAD"),
    "git.short_commit": ("rev-parse", "--short", "HEAD"),
    "git.count": ("rev-list", "--count", "HEAD"),
    "git.branch": ("symbolic-ref", "--short", "HEAD"),
    "git.tag": ("describe", "--tags", "--exact-match", "HEAD"),
    "git.datetime": ("log", "-1", "--format=%ct", "HEAD"),
}


class ExtraMetadata:
    """Resolve one render's fields from a shared UTC instant and Git values."""

    def __init__(self, project: ProjectContext):
        self.project = project
        self.git = lru_cache(maxsize=None)(self._git)

    def render(
        self,
        reserved: set[str],
        strict: bool = False,
        warn: Callable[[str], None] | None = None,
    ) -> dict[str, str]:
        metadata = self.project.qgsmith_settings.get("metadata", {})
        if not isinstance(metadata, dict) or not isinstance(
            metadata.get("extra", {}), dict
        ):
            raise MetadataError("Expected a metadata.extra table")
        result = {}
        report = warn or logging.getLogger(__name__).warning
        for key, template in metadata.get("extra", {}).items():
            self._check_key(key, reserved)
            value = self._expand(key, template)
            if value is not None:
                result[key] = value
            elif strict:
                raise MetadataError(
                    f"Git data unavailable for metadata.extra.{key}"
                )
            else:
                report(f"Skipped metadata.extra.{key}: Git data unavailable")
        return result

    @staticmethod
    def _check_key(key: str, reserved: set[str]) -> None:
        if (
            not re.fullmatch(r"[a-zA-Z_][\w.-]*", key)
            or key.lower() in reserved
        ):
            raise MetadataError(
                f"Invalid or reserved metadata.extra key: {key}"
            )
        reserved.add(key.lower())

    def _expand(self, key: str, template: str) -> str | None:
        label = f"metadata.extra.{key}"
        text = single_line(template, label)
        parts = []
        try:
            for literal, name, spec, conversion in Formatter().parse(text):
                parts.append(literal)
                if name is not None:
                    if conversion or "{" in spec or "}" in spec:
                        raise ValueError("unsupported formatting")
                    parts.append(self._value(name, spec))
        except (ValueError, OverflowError, OSError) as exc:
            raise MetadataError(f"Invalid {label}: {exc}") from exc
        if None in parts:
            return None
        return single_line("".join(parts), label)

    def _value(self, name: str, spec: str) -> str | None:
        if name in ("build.datetime", "build.date", "git.datetime"):
            return self._date(name, spec)
        if spec:
            raise ValueError("only dates accept format specifiers")
        if name == "project.name":
            return self.project.name
        if name == "project.version":
            return single_line(
                self.project.project_settings.get("version"), name
            )
        if name in _GIT:
            return self.git(name)
        raise ValueError(f"unknown placeholder {name!r}")

    @cached_property
    def instant(self) -> datetime:
        epoch = os.environ.get("SOURCE_DATE_EPOCH")
        if epoch is None:
            return datetime.now(timezone.utc)
        if not re.fullmatch(r"[0-9]+", epoch):
            raise ValueError("invalid SOURCE_DATE_EPOCH")
        return datetime.fromtimestamp(int(epoch), timezone.utc)

    def _date(self, name: str, spec: str) -> str | None:
        if re.search(r"%(?![%YymdHMSjzZaAbB])", spec.replace("%%", "")):
            raise ValueError("unsupported date format")
        if name == "git.datetime":
            epoch = self.git(name)
            if epoch is None:
                return None
            instant = datetime.fromtimestamp(int(epoch), timezone.utc)
        else:
            instant = self.instant
        default = "%Y-%m-%d" if name == "build.date" else "%Y-%m-%dT%H:%M:%SZ"
        return instant.strftime(spec or default)

    def _git(self, name: str) -> str | None:
        root = self.project.root
        if not (root / ".git").exists():
            return None
        try:
            output = subprocess.check_output(
                ["git", "--no-pager", *_GIT[name]],
                cwd=root,
                stderr=subprocess.DEVNULL,
                timeout=5,
                text=True,
                env={
                    k: v
                    for k, v in os.environ.items()
                    if not k.startswith("GIT_")
                },
            )
        except (OSError, subprocess.SubprocessError, UnicodeError):
            return None
        return output.strip() or None
