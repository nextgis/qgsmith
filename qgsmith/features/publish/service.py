from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from qgsmith.features.check import Artifact, check, validate_identity
from qgsmith.features.pack.packager import PackOptions, PluginPackager
from qgsmith.project.context import ProjectContext

from .forge import prepare_forge
from .plan import Target
from .qgis import prepare_qgis
from .repka import prepare_repka


def prepare_target(target: Target, artifact: Artifact) -> Callable[[], None]:
    if target.provider == "qgis":
        return prepare_qgis(artifact)
    if target.provider == "repka":
        return prepare_repka(target, artifact)
    if target.provider in ("github", "gitlab"):
        return prepare_forge(target, artifact)
    raise RuntimeError(f"Unavailable provider: {target.provider}")


@contextmanager
def snapshot(
    project: ProjectContext, archive: Path | None
) -> Iterator[Artifact]:
    with TemporaryDirectory() as directory:
        validate_identity(project)
        root = Path(directory)
        if archive is None:
            path = PluginPackager(project).pack(PackOptions(output=root))
        else:
            path = root / archive.name
            copyfile(archive, path)
        yield check(project, path)


def publish(
    targets: list[Target],
    artifact: Artifact,
    prepare: Callable[[Target, Artifact], Callable[[], None]],
    report: Callable[[str], None],
) -> None:
    uploads = [(target, prepare(target, artifact)) for target in targets]
    for target, upload in uploads:
        report(f"Publishing to {target.name}")
        try:
            upload()
        except Exception as exc:
            raise RuntimeError(
                f"{target.name}: publication not confirmed; "
                "inspect the destination before retrying"
            ) from exc
        report(f"Published to {target.name}")
