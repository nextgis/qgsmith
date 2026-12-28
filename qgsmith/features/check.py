"""Validate the actual release archive without importing the plugin."""

import json
import re
import stat
import subprocess
import sys
from configparser import ConfigParser, Error
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile, ZipInfo

from qgsmith.features.build_cmd.builder import PluginBuilder
from qgsmith.features.build_cmd.versions import plugin_version
from qgsmith.features.pack.packager import PluginPackager
from qgsmith.features.scanning import scan_secrets, style_report
from qgsmith.project.context import ProjectContext


@dataclass(frozen=True)
class Artifact:
    path: Path
    package: str
    version: str
    digest: str
    notes: str
    experimental: bool
    advisories: tuple[str, ...] = ()


def _unpack(archive: ZipFile, root: Path, package: str) -> None:
    seen = set()
    total = 0
    for member in archive.infolist():
        name = _member_name(member, package, seen)
        total += member.file_size
        if total > 512 * 1024**2:
            raise ValueError("Unpacked plugin exceeds 512 MiB")
        if not member.is_dir():
            _write_source(root / name, archive.read(member), name)


def _member_name(member: ZipInfo, package: str, seen: set[str]) -> str:
    name = member.filename.removesuffix("/")
    parts = name.split("/")
    if (
        parts[0] != package
        or any(part in ("", ".", "..") for part in parts)
        or "\\" in name
        or ":" in name
        or stat.S_ISLNK(member.external_attr >> 16)
        or name.casefold() in seen
    ):
        raise ValueError(f"Invalid or duplicate archive path: {name!r}")
    seen.add(name.casefold())
    return name


def _write_source(path: Path, data: bytes, name: str) -> None:
    if path.suffix == ".py":
        try:
            compile(data, name, "exec", dont_inherit=True)
        except SyntaxError as exc:
            raise ValueError(f"{name}:{exc.lineno}: {exc.msg}") from exc
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(data)


def _bandit(root: Path) -> None:
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-m", "bandit", "-qr", ".", "-f", "json"],
            cwd=root,
            capture_output=True,
            timeout=180,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Bandit timed out") from exc
    if b"No module named bandit" in result.stderr:
        raise RuntimeError(
            "Install security checks with pip install 'qgsmith[check]'"
        )
    if result.returncode not in (0, 1) or not result.stdout:
        raise RuntimeError("Bandit could not scan the archive")
    report = json.loads(result.stdout)
    if report["errors"] or not report["metrics"]["_totals"]["loc"]:
        raise RuntimeError("Bandit skipped files or found no Python code")
    if result.returncode or report["results"]:
        issues = [
            f"{r['filename']}:{r['line_number']} {r['test_id']}"
            f" {r['issue_text']}"
            for r in report["results"]
        ]
        raise RuntimeError("Bandit failed:\n" + "\n".join(issues))


def validate_identity(project: ProjectContext) -> str:
    version = plugin_version(project.project_settings.get("version"))
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", project.name):
        raise ValueError("Invalid plugin package name")
    return version


def check(project: ProjectContext, archive: Path | None = None) -> Artifact:
    version = validate_identity(project)
    path = (archive or PluginPackager(project).pack()).resolve()
    if path.suffix != ".zip":
        raise ValueError("Expected a ZIP archive")
    digest = sha256(path.read_bytes()).hexdigest()
    with TemporaryDirectory() as directory:
        root = Path(directory)
        plugin = root / project.name
        metadata = ConfigParser(interpolation=None)
        try:
            with ZipFile(path) as source:
                _unpack(source, root, project.name)
            if not (plugin / "__init__.py").is_file():
                raise ValueError("Missing plugin __init__.py")
            metadata.read_string((plugin / "metadata.txt").read_text("utf-8"))
        except (BadZipFile, Error) as exc:
            raise ValueError(f"Invalid plugin archive: {exc}") from exc
        for field in (
            "name",
            "version",
            "author",
            "email",
            "description",
            "about",
            "qgisMinimumVersion",
        ):
            if not metadata.get("general", field, fallback="").strip():
                raise ValueError(f"Missing metadata: {field}")
        fields = metadata["general"]
        if fields["version"] != version:
            raise ValueError("Plugin version differs from pyproject.toml")
        PluginBuilder(project).verify_translations(root)
        _bandit(root)
        scan_secrets(root)
        style = style_report(root)
    return Artifact(
        path,
        project.name,
        version,
        digest,
        fields.get("changelog", ""),
        fields.getboolean("experimental", False),
        (f"Flake8: {style}",) if style else (),
    )
