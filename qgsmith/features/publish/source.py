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

from qgsmith.features.build_cmd.builder import PluginBuilder
from qgsmith.features.check import Artifact
from qgsmith.project.context import ProjectContext

from .policy import Review


def _public_page(url: str) -> str:
    for _ in range(6):
        status, location = _get(url)
        if status == 200:
            return url
        if status not in (301, 302, 303, 307, 308) or not location:
            break
        url = urljoin(url, location)
    raise ValueError("Public page unavailable")


def _get(url: str) -> tuple[int, str | None]:
    parsed = urlsplit(url)
    host = parsed.hostname
    if (
        parsed.scheme != "https"
        or not host
        or parsed.username is not None
        or parsed.port not in (None, 443)
    ):
        raise ValueError("Expected public HTTPS URL")
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not addresses or any(
        not ipaddress.ip_address(a[4][0]).is_global for a in addresses
    ):
        raise ValueError("Non-public address")
    if any(
        segment in {"login", "sign_in", "signin"}
        for segment in parsed.path.lower().split("/")
    ):
        raise ValueError("Sign-in required")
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
        raise RuntimeError(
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
        expected = {
            p.as_posix()
            for p in (
                *build.mapping.values(),
                *build.resources,
                *build.translations,
            )
        }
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
        for source, dest in build.mapping.items():
            if dest.as_posix() == metadata:
                continue
            relative = source.resolve().relative_to(project.root).as_posix()
            if (
                relative not in tracked
                or source.is_symlink()
                or archive.read(dest.as_posix()) != source.read_bytes()
            ):
                raise ValueError(f"Source mismatch: {relative}")


def verify_public(
    project: ProjectContext, artifact: Artifact, review: Review
) -> str:
    pages = {}
    for key, url in review.links.items():
        try:
            pages[key] = _public_page(url)
        except (OSError, HTTPException, ValueError) as exc:
            raise RuntimeError(
                f"Cannot verify public metadata link: {key}"
            ) from exc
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
