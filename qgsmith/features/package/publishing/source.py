# SPDX-License-Identifier: GPL-2.0-or-later

"""Check release inputs against an anonymously advertised Git revision."""

import ast
import ipaddress
import os
import socket
import subprocess
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urljoin, urlsplit
from zipfile import ZipFile

from qgsmith.features.build.builder import PluginBuilder
from qgsmith.features.project.context import ProjectContext

from ..validation.check import Artifact
from .policy import Review


class PublicSourceError(RuntimeError):
    """Public links or the associated Git revision could not be verified."""


class PublicPageError(ValueError):
    """A public link did not pass the page and redirect checks."""


def _public_page(url: str) -> str:
    for _ in range(6):
        status, location = _get(url)
        if status == 200:
            return url
        if status not in (301, 302, 303, 307, 308) or not location:
            raise PublicPageError(f"Public page unavailable (HTTP {status})")
        url = urljoin(url, location)
    raise PublicPageError("Too many redirects for public page")


def _get(url: str) -> tuple[int, str | None]:
    try:
        parsed = urlsplit(url)
        host, port = parsed.hostname, parsed.port
    except ValueError as exc:
        raise PublicPageError("Invalid public HTTPS URL") from exc
    if (
        parsed.scheme != "https"
        or not host
        or parsed.username is not None
        or port not in (None, 443)
    ):
        raise PublicPageError("Expected public HTTPS URL")
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not addresses or any(
        not ipaddress.ip_address(a[4][0]).is_global for a in addresses
    ):
        raise PublicPageError("Non-public address")
    if any(
        segment in {"login", "sign_in", "signin"}
        for segment in parsed.path.lower().split("/")
    ):
        raise PublicPageError("Sign-in required")
    connection = HTTPSConnection(host, timeout=12)
    try:
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        connection.request("GET", path, headers={"User-Agent": "qgsmith"})
        response = connection.getresponse()
        return response.status, response.getheader("Location")
    finally:
        connection.close()


def _git(root: Path, *args: str, anonymous: bool = False) -> str:
    env = None
    if anonymous:
        env = {
            k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ
        }
        env.update(
            HOME=str(root),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_TERMINAL_PROMPT="0",
            GIT_ALLOW_PROTOCOL="https",
            GIT_CONFIG_GLOBAL=os.devnull,
        )
    try:
        return (
            subprocess.run(
                ["git", *args],
                cwd=root,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=True,
                timeout=30,
            )
            .stdout.decode()
            .strip()
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise PublicSourceError(
            f"Git {args[0]} failed; verify checkout and public access"
        ) from exc


def _resource_code(data: str | bytes) -> str:
    # RCC embeds filesystem timestamps in the compiled Qt resource index.
    tree = ast.parse(data)
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        name = node.targets[0]
        if isinstance(name, ast.Name) and name.id == "qt_resource_struct":
            if isinstance(node.value, ast.Constant) and isinstance(
                node.value.value, bytes
            ):
                node.value = ast.Constant(b"")
    return ast.dump(tree)


def _compare(project: ProjectContext, artifact: Artifact) -> None:
    build = PluginBuilder(project).build()
    tracked = set(_git(project.root, "ls-files", "-z").split("\0"))
    if "pyproject.toml" not in tracked:
        raise ValueError("The build configuration must be tracked by Git")
    if not any(
        Path(p).stem.lower() == "readme" and "/" not in p for p in tracked
    ):
        raise ValueError("Include a tracked README in the repository")
    if any(p.lower().endswith(".zip") for p in tracked):
        raise ValueError("Remove tracked ZIP archives from the repository")
    metadata = f"{artifact.package}/metadata.txt"
    with ZipFile(artifact.path) as archive:
        expected = {p.as_posix() for p in build.paths()}
        actual = {m.filename for m in archive.infolist() if not m.is_dir()}
        if expected != actual:
            raise ValueError(
                f"Archive manifest differs: {sorted(expected ^ actual)[:5]}"
            )
        for path, code in build.resources.items():
            if _resource_code(archive.read(path.as_posix())) != _resource_code(
                code
            ):
                raise ValueError(f"Generated resource code differs: {path}")
        if (
            archive.read(metadata).decode().splitlines()
            != build.metadata.splitlines()
        ):
            raise ValueError("ZIP metadata differs from project metadata")
        sources = build.mapping | {
            path: source for path, (source, _) in build.runtime_forms.items()
        }
        for dest, source in sources.items():
            relative = source.resolve().relative_to(project.root).as_posix()
            if relative not in tracked or source.is_symlink():
                raise ValueError(f"Source mismatch: {relative}")
            adapted = build.runtime_forms.get(dest)
            data = adapted[1] if adapted else source.read_bytes()
            if archive.read(dest.as_posix()) != data:
                raise ValueError(f"Source mismatch: {relative}")


def _verify_link(key: str, url: str) -> str:
    try:
        return _public_page(url)
    except socket.gaierror as exc:
        raise PublicSourceError(
            f"Cannot verify public metadata link: {key} (DNS lookup failed)"
        ) from exc
    except (OSError, HTTPException) as exc:
        raise PublicSourceError(
            f"Cannot verify public metadata link: {key} (HTTPS request failed)"
        ) from exc
    except PublicPageError as exc:
        raise PublicSourceError(
            f"Cannot verify public metadata link: {key} ({exc})"
        ) from exc


def verify_public(
    project: ProjectContext, artifact: Artifact, review: Review
) -> str:
    pages = {key: _verify_link(key, url) for key, url in review.links.items()}
    repo = pages["repository"].rstrip("/")
    if urlsplit(repo).query or urlsplit(repo).fragment:
        raise ValueError("Use a public Git repository root URL")
    revision = _git(project.root, "rev-parse", "HEAD")
    if _git(project.root, "status", "--porcelain", "--untracked-files=no"):
        raise ValueError("Commit tracked changes before QGIS publication")
    with TemporaryDirectory() as directory:
        refs = _git(
            Path(directory),
            "ls-remote",
            repo,
            "HEAD",
            f"refs/tags/{artifact.version}*",
            f"refs/tags/v{artifact.version}*",
            anonymous=True,
        )
    allowed = {
        "HEAD",
        *(
            f"refs/tags/{prefix}{artifact.version}{suffix}"
            for prefix in ("", "v")
            for suffix in ("", "^{}")
        ),
    }
    if not any(
        line.split() == [revision, ref]
        for line in refs.splitlines()
        for ref in allowed
    ):
        raise ValueError(
            "Local HEAD must match public HEAD or the release tag"
        )
    _compare(project, artifact)
    return revision
