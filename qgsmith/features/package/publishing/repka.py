# SPDX-License-Identifier: GPL-2.0-or-later

from collections.abc import Callable
from hashlib import sha256

from ..validation.check import Artifact
from .errors import PublicationError
from .plan import Target


def _identity(release):
    # Reading an asset during preflight may increment its download counter.
    return release.tags, [(a.id, a.name) for a in release.assets]


def _digest(client, release, name):
    matches = [a for a in release.assets if a.name == name]
    if len(matches) != 1 or not matches[0].id:
        raise PublicationError(f"Expected one Repka asset named {name}")
    data = client.assets.download(matches[0].id)
    if not data.startswith(b"PK\x03\x04"):
        raise PublicationError("Invalid Repka ZIP")
    return sha256(data).hexdigest()


def prepare_repka(
    target: Target, artifact: Artifact, *, replace: bool = False
) -> Callable[[], None] | None:
    try:
        from repka_sdk import (
            BasicAuthProvider,
            ReleaseInput,
            RepkaClient,
            RepositoryType,
        )
        from repka_sdk.config import resolve_configuration
    except ImportError as exc:
        raise PublicationError(
            "Install Repka with pip install 'qgsmith[repka]'"
        ) from exc

    try:
        config = resolve_configuration(target.server)
        if not config.username or not config.password:
            raise ValueError("Missing credentials")
        auth = BasicAuthProvider(config.username, config.password)
        with RepkaClient(
            target.server, auth_provider=auth, retries=0
        ) as client:
            repo = client.repositories.get(target.repository)
            package = client.packages.get(target.package, repository=repo)
            if (
                repo.type != RepositoryType.QGIS
                or package.repository_id != repo.id
            ):
                raise ValueError("Invalid QGIS repository or package")
            releases = client.releases.list(package)
            matches = [
                r
                for r in releases
                if r.name == target.tag or target.tag in r.tags
            ]
            if len(matches) > 1:
                raise ValueError("Ambiguous Repka release")
            name = artifact.path.name
            if matches:
                old = client.releases.get(matches[0].id)
                digest = _digest(client, old, name)
    except Exception as exc:
        raise PublicationError(
            f"{target.name}: check Repka credentials, repository and package"
        ) from exc
    if matches:
        if digest == artifact.digest:
            return None
        if not replace:
            raise PublicationError(
                f"{target.name}: conflicting ZIP, SHA-256 {digest}"
            )

        def swap() -> None:
            with RepkaClient(
                target.server, auth_provider=auth, retries=0
            ) as client:
                new = client.assets.upload(artifact.path)
                current = client.releases.get(old.id)
                if _identity(current) != _identity(old):
                    raise PublicationError("Repka release changed")
                assets = [new if a.name == name else a for a in current.assets]
                updated = client.releases.update(
                    old.id, ReleaseInput(assets=assets), package=package
                )
                if _digest(client, updated, name) != artifact.digest:
                    raise PublicationError("Repka checksum mismatch")

        return swap

    def upload() -> None:
        write = ReleaseInput(
            name=target.tag, description=artifact.notes, tags=[target.tag]
        )
        with RepkaClient(
            target.server, auth_provider=auth, retries=0
        ) as client:
            release = client.releases.create_from_paths(
                package, [artifact.path], write, version_tag=target.tag
            )
            if _digest(client, release, name) != artifact.digest:
                raise PublicationError("Repka checksum mismatch")

    return upload
