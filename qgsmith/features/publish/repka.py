from collections.abc import Callable

from qgsmith.features.check import Artifact

from .plan import Target


def prepare_repka(target: Target, artifact: Artifact) -> Callable[[], None]:
    try:
        from repka_sdk import (
            BasicAuthProvider,
            ReleaseInput,
            RepkaClient,
            RepositoryType,
        )
        from repka_sdk.config import resolve_configuration
    except ImportError as exc:
        raise RuntimeError(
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
    except Exception as exc:
        raise RuntimeError(
            f"{target.name}: check Repka credentials, repository and package"
        ) from exc
    if any(r.name == target.tag or target.tag in r.tags for r in releases):
        raise RuntimeError(f"{target.name}: release already exists")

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
            if not any(a.name == artifact.path.name for a in release.assets):
                raise RuntimeError("Repka asset not found")

    return upload
