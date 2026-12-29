# SPDX-License-Identifier: GPL-2.0-or-later

from configparser import Error
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from qgsmith.features.project.metadata_ini import MetadataIni

from .packager import archive_info
from .validation.check import archive_member_name


@dataclass(frozen=True)
class PackageInfo:
    """Describe a ZIP and its metadata without extracting or importing it."""

    path: Path
    package: str
    metadata: dict[str, str]
    files: tuple[str, ...]
    size: int
    unpacked_size: int
    digest: str
    build_info: dict
    warnings: tuple[str, ...]

    @classmethod
    def read(cls, path: Path) -> "PackageInfo":
        """Read an identified plugin archive, rejecting unsafe member names."""
        ini = MetadataIni()
        digest = sha256()
        with path.open("rb") as stream:
            try:
                with ZipFile(stream) as archive:
                    build_info = archive_info(archive.comment)
                    members = archive.infolist()
                    if not members:
                        raise ValueError("Plugin archive is empty")
                    package = members[0].filename.split("/", 1)[0]
                    seen = set()
                    names = [
                        archive_member_name(member, package, seen)
                        for member in members
                    ]
                    files = tuple(
                        sorted(
                            name
                            for name, member in zip(
                                names, members, strict=True
                            )
                            if not member.is_dir()
                        )
                    )
                    name = f"{package}/metadata.txt"
                    if name not in files:
                        raise ValueError(f"Missing {name}")
                    member = archive.getinfo(name)
                    if member.flag_bits & 1:
                        raise ValueError("ZIP metadata is encrypted")
                    if member.file_size > 1024**2:
                        raise ValueError("ZIP metadata exceeds 1 MiB")
                    metadata = ini.read(archive.read(name).decode("utf-8-sig"))
            except (BadZipFile, Error, UnicodeError) as error:
                raise ValueError(
                    "Cannot read plugin ZIP or metadata; check the archive"
                ) from error
            stream.seek(0)
            for block in iter(lambda: stream.read(1024**2), b""):
                digest.update(block)
            size = stream.tell()
        return cls(
            path,
            package,
            dict(metadata["general"]),
            files,
            size,
            sum(member.file_size for member in members),
            digest.hexdigest(),
            build_info,
            tuple(ini.warnings),
        )
