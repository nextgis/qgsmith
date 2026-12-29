# SPDX-License-Identifier: GPL-2.0-or-later

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from .paths import relative_path

RECEIPT_VERSION = 3
PENDING_VERSION = 2
PENDING_INDEX = "index.json"


@dataclass(frozen=True)
class FileIdentity:
    """Record the filesystem identity and contents of one published file."""

    device: int
    inode: int
    modified_ns: int
    digest: str

    @classmethod
    def at(cls, path: Path, data: bytes) -> "FileIdentity":
        stat = path.stat()
        digest = sha256(data).hexdigest()
        return cls(stat.st_dev, stat.st_ino, stat.st_mtime_ns, digest)

    @classmethod
    def parse(cls, record: object) -> "FileIdentity":
        if (
            not isinstance(record, list)
            or len(record) != 4
            or any(type(value) is not int for value in record[:3])
        ):
            raise ValueError("Invalid build receipt file identity")
        digest = record[3]
        if not isinstance(digest, str) or not re.fullmatch(
            r"[0-9a-f]{64}", digest
        ):
            raise ValueError("Invalid build receipt digest")
        return cls(*record[:3], digest)

    def matches(self, path: Path, data: bytes) -> bool:
        return self == self.at(path, data)


@dataclass(frozen=True)
class PendingFile:
    """Describe one proposed publication as recorded in the pending index."""

    target: Path
    staged: FileIdentity
    replacing: bool


@dataclass(frozen=True)
class BuildState:
    """Locate and decode state belonging to one project and destination.

    Recognition is for source discovery. It does not prove that the current
    files are owned or grant permission to modify a destination.
    """

    project: Path
    root: Path
    package: str
    standalone: bool = False

    @property
    def receipt(self) -> Path:
        prefix = ".qgsmith+i18n-" if self.standalone else ".qgsmith-"
        return self.root / f"{prefix}{self.package}.json"

    @property
    def pending(self) -> Path:
        return self.receipt.with_suffix(".pending")

    def recognized(self) -> bool:
        """Recognize a completed build or a structurally valid journal."""
        if self._recognize(self.receipt, self.read_receipt):
            return True
        return not self.pending.is_symlink() and self._recognize(
            self.pending / PENDING_INDEX, self.read_pending
        )

    @staticmethod
    def _recognize(path: Path, read: Callable[[bytes], object]) -> bool:
        try:
            if path.resolve() != path or not path.is_file():
                return False
            read(path.read_bytes())
        except (ValueError, OSError):
            return False
        return True

    def read_receipt(self, contents: bytes) -> dict[Path, FileIdentity] | None:
        """Decode current identities or return None for a legacy receipt."""
        data = json.loads(contents)
        if isinstance(data, dict) and data.get("project") == str(self.project):
            files = data.get("files")
            version = data.get("version")
            if (version == 1 and isinstance(files, list)) or (
                version == 2 and isinstance(files, dict)
            ):
                return None
            if version == RECEIPT_VERSION and isinstance(files, dict):
                return {
                    self.relative(name): FileIdentity.parse(record)
                    for name, record in files.items()
                }
        raise ValueError(f"Invalid build receipt: {self.receipt}")

    def read_pending(self, contents: bytes) -> list[PendingFile]:
        """Decode the journal without inspecting or changing staged files."""
        path = self.pending / PENDING_INDEX
        try:
            data = json.loads(contents)
        except ValueError as error:
            raise ValueError(f"Invalid build publication: {path}") from error
        if (
            not isinstance(data, dict)
            or data.get("version") != PENDING_VERSION
            or data.get("project") != str(self.project)
            or not isinstance(data.get("files"), list)
            or not data["files"]
        ):
            raise ValueError(f"Invalid build publication: {path}")
        return [self._pending_file(record) for record in data["files"]]

    def _pending_file(self, record: object) -> PendingFile:
        if (
            not isinstance(record, list)
            or len(record) != 3
            or type(record[2]) is not bool
        ):
            raise ValueError(
                f"Invalid build publication record: {self.pending}"
            )
        name, staged, replacing = record
        return PendingFile(
            self.relative(name), FileIdentity.parse(staged), replacing
        )

    def relative(self, text: object) -> Path:
        """Validate a recorded output path relative to the publication root."""
        path = relative_path(text, "build receipt")
        package = Path(self.package)
        if not path.parts or (
            not self.standalone
            and (path == package or not path.is_relative_to(package))
        ):
            raise ValueError(f"Invalid build receipt path: {path}")
        return path
