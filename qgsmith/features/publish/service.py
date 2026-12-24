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
from .policy import CHECKLIST, inspect_archive
from .qgis import prepare_qgis
from .repka import prepare_repka
from .source import verify_public


def prepare_target(
    target: Target, artifact: Artifact, *, replace: bool = False
) -> Callable[[], None] | None:
    if target.provider == "repka":
        return prepare_repka(target, artifact, replace=replace)
    if target.provider in ("github", "gitlab"):
        return prepare_forge(target, artifact, replace=replace)
    raise RuntimeError(f"Unavailable provider: {target.provider}")


def review_qgis(
    project: ProjectContext,
    artifact: Artifact,
    report: Callable[[str], None],
    *,
    online: bool,
) -> None:
    review = inspect_archive(artifact)
    report(f"Description: {review.description}")
    report(f"Contact: {review.email}")
    for key, url in review.links.items():
        report(f"{key}: {url}")
    for warning in review.warnings:
        report(f"Advisory: {warning}")
    if online:
        revision = verify_public(project, artifact, review)
        report(f"Public Git revision: {revision}")
    else:
        report("Offline: public links and repository not verified")
    report(
        "Review GPL compatibility, third-party licenses and dependency "
        "instructions in About."
    )


def prepare_submission(
    project: ProjectContext,
    artifact: Artifact,
    report: Callable[[str], None],
    confirm: Callable[[str, str], bool],
) -> Callable[[], None] | None:
    review_qgis(project, artifact, report, online=True)
    for key, question in CHECKLIST.items():
        if not confirm(key, question):
            raise RuntimeError(f"QGIS checklist not confirmed: {key}")
    return prepare_qgis(artifact)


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
    prepare: Callable[[Target, Artifact], Callable[[], None] | None],
    report: Callable[[str], None],
) -> None:
    uploads = [(target, prepare(target, artifact)) for target in targets]
    for target, upload in uploads:
        if upload is None:
            report(f"Skipped {target.name}: identical ZIP (SHA-256)")
            continue
        report(f"Publishing to {target.name}")
        _upload(target, upload)
        message = f"Published to {target.name}"
        if target.provider == "qgis":
            message = f"Submitted to {target.name}; check QGIS status"
        report(message)


def _upload(target: Target, upload: Callable[[], None]) -> None:
    try:
        upload()
    except Exception as exc:
        raise RuntimeError(
            f"{target.name}: publication not confirmed; "
            "inspect the destination before retrying"
        ) from exc
