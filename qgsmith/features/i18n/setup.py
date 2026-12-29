# SPDX-License-Identifier: GPL-2.0-or-later

"""Install and verify independent copies of the plugin translation runtime."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from packaging.version import Version

from qgsmith.features.project.context import ProjectContext
from qgsmith.infrastructure.filesystem.atomic import Replacement, commit_files

from ._contract import MANIFEST_VERSION, RUNTIME_VERSION
from .config import project_config

RECEIPT = ".qgsmith-runtime.json"
FILES = ("__init__.py", "_runtime.py", "_markers.py", "_locale.py")


@dataclass(frozen=True)
class RuntimeReceipt:
    """Bind a supported runtime version to the exact managed file set."""

    version: str
    files: dict[str, str]

    def encode(self) -> bytes:
        record = {
            "version": self.version,
            "manifest": MANIFEST_VERSION,
            "files": self.files,
        }
        return (json.dumps(record, indent=2) + "\n").encode()

    @classmethod
    def verified(
        cls,
        directory: Path,
        data: bytes,
        originals: Mapping[str, bytes | None],
    ) -> "RuntimeReceipt":
        """Reject incompatible receipts and missing or modified modules."""
        record = json.loads(data)
        if (
            not isinstance(record, dict)
            or not isinstance(record.get("files"), dict)
            or set(record["files"]) != set(FILES)
        ):
            raise ValueError(f"Invalid runtime receipt: {directory}")
        if record.get("manifest") != MANIFEST_VERSION:
            raise ValueError(f"Incompatible runtime manifest: {directory}")
        version = record.get("version")
        if not isinstance(version, str) or Version(version) > Version(
            RUNTIME_VERSION
        ):
            raise ValueError(
                f"Unsupported runtime version {version}: {directory}"
            )
        receipt = cls(version, record["files"])
        for name in FILES:
            raw = originals[name]
            if raw is None or sha256(raw).hexdigest() != receipt.files[name]:
                raise ValueError(
                    f"Missing or modified runtime file: {directory / name}"
                )
        return receipt


@dataclass(frozen=True)
class Installation:
    """Represent verified originals and guarded changes for one runtime."""

    directory: Path
    version: str | None
    changes: list[Replacement]

    @property
    def current(self) -> bool:
        return all(f.data == f.original for f in self.changes)

    @classmethod
    def plan(cls, directory: Path, data: dict[str, bytes]) -> "Installation":
        originals = {}
        for name in data:
            path = directory / name
            if path.resolve() != path or path.is_symlink():
                raise ValueError(f"Unsafe runtime path: {path}")
            originals[name] = path.read_bytes() if path.exists() else None
        receipt = originals[RECEIPT]
        version = None
        if receipt is None:
            if any(raw is not None for raw in originals.values()):
                raise ValueError(
                    f"Refusing to overwrite unmanaged files: {directory}"
                )
        else:
            record = RuntimeReceipt.verified(directory, receipt, originals)
            version = record.version
        files = [
            Replacement(directory / name, originals[name], raw)
            for name, raw in data.items()
        ]
        return cls(directory, version, files)


@dataclass(frozen=True)
class RuntimeSetup:
    """Plan all runtime copies before creating any directories.

    Check and update discover existing receipts when no target is explicit.
    Publication is atomic per file; earlier files survive a later failure.
    """

    project: ProjectContext
    domain: str | None
    output: Path | None

    def run(
        self, *, check: bool, update: bool, dry_run: bool
    ) -> list[Installation]:
        """Return the pre-write plans, including for checks and previews."""
        paths = self._destinations(check or update)
        root = Path(__file__).parent / "runtime"
        data = {name: (root / name).read_bytes() for name in FILES}
        hashes = {k: sha256(v).hexdigest() for k, v in data.items()}
        data[RECEIPT] = RuntimeReceipt(RUNTIME_VERSION, hashes).encode()
        plans = [Installation.plan(path, data) for path in paths]
        if check or dry_run:
            return plans
        for plan in plans:
            if plan.version and not plan.current and not update:
                raise ValueError(f"Use setup --update for {plan.directory}")
        for plan in plans:
            plan.directory.mkdir(parents=True, exist_ok=True)
        commit_files([file for plan in plans for file in plan.changes])
        return plans

    def _destinations(self, all_installed: bool) -> list[Path]:
        root = self.project.source_root
        domains = project_config(self.project).domains
        if self.output is not None:
            if self.output.is_absolute():
                raise ValueError("Expected project-relative output")
            paths = {self.project.root / self.output}
        elif self.domain is not None:
            settings = domains.get(self.domain)
            if not settings or not settings.runtime:
                raise ValueError(f"Configure runtime for domain {self.domain}")
            paths = {self.project.root / settings.runtime}
        else:
            paths = {root / "i18n"}
            paths.update(
                self.project.root / d.runtime
                for d in domains.values()
                if d.runtime
            )
            if all_installed:
                paths.update(p.parent for p in root.rglob(RECEIPT))
        for path in paths:
            if (
                path == root
                or not path.is_relative_to(root)
                or path.resolve() != path
                or not path.name.isidentifier()
            ):
                raise ValueError(f"Unsafe runtime directory: {path}")
        return sorted(paths)
