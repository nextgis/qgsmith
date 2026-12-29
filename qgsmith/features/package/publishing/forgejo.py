# SPDX-License-Identifier: GPL-2.0-or-later

"""Publish through an authenticated Forgejo CLI without handling tokens."""

import shutil
import subprocess
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from packaging.version import Version

from ..validation.check import Artifact
from .errors import PublicationError
from .plan import Target


class Forgejo:
    """Use fj's tag lookup for identity and title lookup for downloads."""

    def __init__(self, target: Target):
        self.target = target

    def _run(
        self, group: str, *args: str, lookup: bool = False
    ) -> bytes | None:
        host = self.target.server.removeprefix("https://")
        command = [
            "fj",
            "--style",
            "minimal",
            "-H",
            host,
            group,
            "-r",
            self.target.repository,
            *args,
        ]
        try:
            result = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=180,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PublicationError(
                "Cannot run fj or command timed out"
            ) from exc
        if not result.returncode:
            return result.stdout
        missing = (
            b"Error: not found:"
            if "--by-tag" in args
            else b"Error: could not find release "
        )
        if lookup and result.stderr.startswith(missing):
            return None
        raise PublicationError(
            f"fj {group} {args[0]} failed for {self.target.name}"
        )

    def _release(self) -> bool:
        # fj 0.7 downloads the first release matching the title, not the tag.
        tagged = self._run(
            "release", "view", "--by-tag", self.target.tag, lookup=True
        )
        named = self._run("release", "view", self.target.title, lookup=True)
        if tagged != named or tagged == b"":
            raise PublicationError(
                "Forgejo release title and tag do not match"
            )
        return tagged is not None

    def _digest(self, name: str) -> str:
        with TemporaryDirectory() as directory:
            output = Path(directory) / "download.zip"
            self._run(
                "release",
                "asset",
                "download",
                self.target.title,
                name,
                "--output",
                str(output),
            )
            if not output.is_file():
                raise PublicationError("Missing Forgejo download")
            return sha256(output.read_bytes()).hexdigest()

    def prepare(
        self, artifact: Artifact, *, replace: bool
    ) -> Callable[[], None] | None:
        """Check before writing and preserve conflicting attachments."""
        if not shutil.which("fj"):
            raise PublicationError("Install fj for Forgejo publication")
        name = artifact.path.name
        if (
            name == "source.zip"
            or name.startswith("-")
            or ":" in str(artifact.path)
        ):
            raise PublicationError("Unsupported Forgejo attachment path")
        ref = self._run("tag", "view", self.target.tag)
        if not ref:
            raise PublicationError("Cannot verify Forgejo tag")
        if self._release():
            digest = self._digest(name)
            if digest == artifact.digest:
                return None
            if replace:
                raise PublicationError(
                    "Forgejo replacement is unsupported by fj"
                )
            raise PublicationError(
                f"Conflicting Forgejo ZIP, SHA-256 {digest}"
            )

        def upload() -> None:
            if (
                self._run("tag", "view", self.target.tag) != ref
                or self._release()
            ):
                raise PublicationError("Forgejo tag or release changed")
            flags = (
                ["--prerelease"]
                if Version(artifact.version).is_prerelease
                else []
            )
            self._run(
                "release",
                "create",
                self.target.title,
                "--tag",
                self.target.tag,
                f"--body={artifact.notes or self.target.title}",
                "--attach",
                str(artifact.path),
                *flags,
            )
            if not self._release() or self._digest(name) != artifact.digest:
                raise PublicationError("Forgejo release checksum mismatch")

        return upload
