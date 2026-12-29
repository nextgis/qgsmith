# SPDX-License-Identifier: GPL-2.0-or-later

"""Create releases for existing tags using the authenticated forge CLI."""

import json
import re
import shutil
import subprocess
from collections.abc import Callable
from hashlib import sha256
from urllib.parse import quote, unquote
from uuid import uuid4

from ..validation.check import Artifact
from .errors import PublicationError
from .plan import Target


def _bytes(command: list[str], *, missing_ok: bool = False) -> bytes:
    try:
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, timeout=180
        )
    except subprocess.TimeoutExpired as exc:
        raise PublicationError(f"{command[0]} timed out") from exc
    if result.returncode:
        if missing_ok and re.search(rb"\b404\b", result.stderr):
            return b""
        raise PublicationError(
            f"{command[0]} failed; check credentials, repository and tag"
        )
    return result.stdout


def _run(command: list[str], *, missing_ok: bool = False) -> str:
    return _bytes(command, missing_ok=missing_ok).decode()


def _asset(data: dict, target: Target, name: str) -> dict:
    assets = data["assets"]
    if target.provider == "gitlab":
        assets = assets["links"]
    matches = [a for a in assets if a["name"] == name]
    if data["tag_name"] != target.tag or len(matches) != 1:
        raise PublicationError(
            f"{target.name}: expected one asset named {name}"
        )
    return matches[0]


def _digest(api: list[str], prefix: str, target: Target, asset: dict) -> str:
    if target.provider == "github":
        digest = asset.get("digest") or ""
        if re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
            return digest[7:]
        endpoint = f"{prefix}/releases/assets/{int(asset['id'])}"
        data = _bytes(
            [*api, endpoint, "-H", "Accept: application/octet-stream"]
        )
    else:
        base = f"https://{target.repository}/uploads/"
        url = asset["url"].replace("/-/uploads/", "/uploads/", 1)
        if not url.startswith(base):
            raise PublicationError("Expected a GitLab project upload")
        secret, _, filename = url[len(base) :].partition("/")
        if (
            not re.fullmatch(r"[a-f0-9]{32}", secret)
            or unquote(filename) != asset["name"]
        ):
            raise PublicationError("Unexpected GitLab upload path")
        endpoint = f"{prefix}/uploads/{secret}/{quote(asset['name'], safe='')}"
        data = _bytes([*api, endpoint])
    if not data.startswith(b"PK\x03\x04"):
        raise PublicationError("Expected a downloadable ZIP")
    return sha256(data).hexdigest()


def _swap_github(api, prefix, repo, target, artifact, old, read):
    suffix = uuid4().hex
    name = artifact.path.name
    temporary = f"pending-{suffix}.zip"
    staged = artifact.path.with_name(temporary)
    shutil.copyfile(artifact.path, staged)
    _run(["gh", "release", "upload", target.tag, str(staged), "--repo", repo])
    new = read(temporary)
    if (
        _digest(api, prefix, target, new) != artifact.digest
        or read(name)["id"] != old["id"]
    ):
        raise PublicationError("Staged ZIP or original asset changed")
    assets = f"{prefix}/releases/assets"
    previous = f"{assets}/{int(old['id'])}"
    current = f"{assets}/{int(new['id'])}"
    _run([*api, previous, "-X", "PATCH", "-f", f"name=previous-{suffix}.zip"])
    _run([*api, current, "-X", "PATCH", "-f", f"name={name}"])
    if read(name)["id"] != new["id"]:
        raise PublicationError("Unexpected replacement asset")
    _run([*api, previous, "-X", "DELETE"])


def _swap_gitlab(api, prefix, repo, tag, artifact, old, read, target):
    result = json.loads(
        _run([*api, f"{prefix}/uploads", "--form", f"file=@{artifact.path}"])
    )
    url = result["url"]
    staged = dict(old, url=repo + url)
    if (
        _digest(api, prefix, target, staged) != artifact.digest
        or read(artifact.path.name) != old
    ):
        raise PublicationError("Unexpected upload or changed GitLab release")
    link = f"{prefix}/releases/{tag}/assets/links/{int(old['id'])}"
    _run([*api, link, "-X", "PUT", "-f", f"url={repo}{url}"])


def prepare_forge(
    target: Target, artifact: Artifact, *, replace: bool = False
) -> Callable[[], None] | None:
    github = target.provider == "github"
    cli = "gh" if github else "glab"
    if not shutil.which(cli):
        raise PublicationError(f"Install {cli} for {target.name}")
    repo = target.repository
    tag = quote(target.tag, safe="")
    if github:
        api = [cli, "api", "--hostname", "github.com"]
        prefix = f"repos/{repo}"
        reference = f"{prefix}/git/ref/tags/{tag}"
        release = f"{prefix}/releases/tags/{tag}"
        repo = f"github.com/{repo}"
        flags = ["--verify-tag", "--title", target.title]
    else:
        host, _, project = repo.partition("/")
        api = [cli, "api", "--hostname", host]
        prefix = f"projects/{quote(project, safe='')}"
        reference = f"{prefix}/repository/tags/{tag}"
        release = f"{prefix}/releases/{tag}"
        repo = f"https://{host}/{project}"
        flags = ["--no-update", "--name", target.title]
    original_ref = _run([*api, reference])
    name = artifact.path.name

    def read(filename):
        return _asset(json.loads(_run([*api, release])), target, filename)

    existing = _run([*api, release], missing_ok=True)
    if existing:
        data = json.loads(existing)
        old = _asset(data, target, name)
        digest = _digest(api, prefix, target, old)
        if digest == artifact.digest:
            return None
        if not replace or data.get("immutable"):
            raise PublicationError(
                f"{target.name}: conflicting ZIP, SHA-256 {digest}"
            )

        def swap() -> None:
            if _run([*api, reference]) != original_ref:
                raise PublicationError("Release tag changed")
            if github:
                _swap_github(api, prefix, repo, target, artifact, old, read)
            else:
                _swap_gitlab(
                    api, prefix, repo, tag, artifact, old, read, target
                )
            if _digest(api, prefix, target, read(name)) != artifact.digest:
                raise PublicationError("Replacement checksum mismatch")

        return swap

    def upload() -> None:
        _run(
            [
                cli,
                "release",
                "create",
                target.tag,
                str(artifact.path),
                "--repo",
                repo,
                *flags,
                "--notes",
                artifact.notes or target.title,
            ]
        )
        if _digest(api, prefix, target, read(name)) != artifact.digest:
            raise PublicationError("Release checksum mismatch")

    return upload
