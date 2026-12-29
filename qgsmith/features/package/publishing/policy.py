# SPDX-License-Identifier: GPL-2.0-or-later

"""Local requirements for updates on plugins.qgis.org."""

import re
from configparser import ConfigParser
from dataclasses import dataclass
from pathlib import PurePosixPath
from zipfile import ZipFile

from ..validation.check import Artifact

CHECKLIST = {
    "structure": (
        "The ZIP follows the QGIS plugin layout, with metadata.txt "
        "and __init__.py in one top-level folder."
    ),
    "source": (
        "The public repository is non-empty and contains the same "
        "sources as this ZIP, excluding compiled files."
    ),
    "english": "The description meaningfully explains the plugin in English.",
    "links": (
        "All metadata links are public, valid and lead to the intended pages."
    ),
    "tested": "I tested this version in QGIS and it works as expected.",
    "contact": (
        "I consent to email contact about my plugins, will keep the "
        "metadata email current and will respond to plugin management"
        " correspondence."
    ),
}


@dataclass(frozen=True)
class Review:
    description: str
    email: str
    links: dict[str, str]
    warnings: tuple[str, ...]


def _inspect_files(archive: ZipFile, package: str) -> list[str]:
    scripts = {".sh", ".ps1", ".bat", ".cmd"}
    warnings = []
    for member in archive.infolist():
        path = PurePosixPath(member.filename)
        if member.is_dir():
            continue
        with archive.open(member) as stream:
            header = stream.read(4)
        _inspect_file(path, header)
        script = path.suffix.lower() in scripts or path.name.startswith(".")
        if (member.external_attr >> 16) & 0o111 or script:
            warnings.append(f"Review file or permissions: {path}")
    if not any(
        PurePosixPath(n).parent == PurePosixPath(package)
        and PurePosixPath(n).stem.upper() in {"LICENSE", "LICENCE", "COPYING"}
        and archive.getinfo(n).file_size
        for n in archive.namelist()
    ):
        raise ValueError("Include a non-empty LICENSE or COPYING file")
    return warnings


def _inspect_file(path: PurePosixPath, header: bytes) -> None:
    if path.suffix.lower() in {
        ".dll",
        ".exe",
        ".so",
        ".pyd",
        ".dylib",
        ".pyc",
        ".pyo",
        ".zip",
    } or header.startswith(
        (b"\x7fELF", b"MZ", b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf")
    ):
        raise ValueError(f"Binary, bytecode or nested ZIP: {path}")
    if any(
        p.startswith(".") or p in {"__pycache__", "__MACOSX"}
        for p in path.parts[:-1]
    ):
        raise ValueError(f"Remove generated or hidden directories: {path}")


def inspect_archive(artifact: Artifact) -> Review:
    if artifact.path.stat().st_size > 25_000_000:
        raise ValueError("QGIS plugin ZIP exceeds 25 MB")
    if not re.fullmatch(r"\d+(?:\.\d+)+", artifact.version, re.ASCII):
        raise ValueError("Use a numeric QGIS release version such as 1.2.3")
    config = ConfigParser(interpolation=None)
    with ZipFile(artifact.path) as archive:
        warnings = _inspect_files(archive, artifact.package)
        config.read_string(
            archive.read(f"{artifact.package}/metadata.txt").decode()
        )
        fields = config["general"]
        icon = fields.get("icon")
        if icon and f"{artifact.package}/{icon}" not in archive.namelist():
            raise ValueError("Metadata icon is missing from ZIP")
    if not artifact.notes.strip():
        raise ValueError("Include a changelog for this QGIS update")
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", fields["email"]):
        raise ValueError("Invalid metadata email")
    description = fields["description"].strip()
    if not re.search("[A-Za-z]", description) or description == fields["name"]:
        raise ValueError("Provide a meaningful English description")
    links = {
        key: fields.get(key, "").strip()
        for key in ("homepage", "tracker", "repository")
    }
    for key, url in links.items():
        if not re.fullmatch(r"https://[^\s@]+", url) or url.lower().endswith(
            ".zip"
        ):
            raise ValueError(f"Expected a public HTTPS page for {key}")
    if (
        "plugin" in fields["name"].lower()
        or "plugin" in artifact.package.lower()
    ):
        warnings.append(
            "Avoid repeating 'plugin' in the title or identifier; "
            "preserve existing identifiers."
        )
    return Review(description, fields["email"], links, tuple(warnings))
