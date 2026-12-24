"""Create releases for existing tags using the authenticated forge CLI."""

import json
import shutil
import subprocess
from collections.abc import Callable
from urllib.parse import quote

from qgsmith.features.check import Artifact

from .plan import Target


def _run(command: list[str], *, missing_ok: bool = False) -> str:
    try:
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL, capture_output=True, timeout=180
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{command[0]} timed out") from exc
    if result.returncode:
        if missing_ok and b"404" in result.stderr:
            return ""
        raise RuntimeError(
            f"{command[0]} failed; check credentials, repository and tag"
        )
    return result.stdout.decode()


def prepare_forge(target: Target, artifact: Artifact) -> Callable[[], None]:
    github = target.provider == "github"
    cli = "gh" if github else "glab"
    if not shutil.which(cli):
        raise RuntimeError(f"Install {cli} for {target.name}")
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
        if "." not in host:
            host, project = "gitlab.com", repo
        api = [cli, "api", "--hostname", host]
        prefix = f"projects/{quote(project, safe='')}"
        reference = f"{prefix}/repository/tags/{tag}"
        release = f"{prefix}/releases/{tag}"
        repo = f"https://{host}/{project}"
        flags = ["--no-update", "--name", target.title]
    _run([*api, reference])
    if _run([*api, release], missing_ok=True):
        raise RuntimeError(f"{target.name}: release already exists")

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
        data = json.loads(_run([*api, release]))
        assets = data["assets"] if github else data["assets"]["links"]
        if data["tag_name"] != target.tag or not any(
            a["name"] == artifact.path.name for a in assets
        ):
            raise RuntimeError("Release asset not found")

    return upload
