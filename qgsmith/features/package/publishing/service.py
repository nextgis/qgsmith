# SPDX-License-Identifier: GPL-2.0-or-later

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from hashlib import sha256
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory, mkdtemp

from qgsmith.features.project.context import ProjectContext

from ..packager import PluginPackager
from ..validation.check import Artifact, check, validate_identity
from .errors import PublicationError
from .forge import prepare_forge
from .forgejo import Forgejo
from .plan import Target
from .policy import CHECKLIST, inspect_archive
from .qgis import prepare_qgis
from .repka import prepare_repka
from .source import verify_public


class PartialPublication(RuntimeError):
    """Some targets were processed before another upload failed.

    The snapshot context attaches the digest and, when retained, the
    path to the exact verified ZIP for recovery.
    """

    verified_archive: Path | None = None
    digest: str = ""

    def __init__(
        self, reason: str, *, unconfirmed: str, not_attempted: list[str]
    ):
        super().__init__(reason)
        self.unconfirmed = unconfirmed
        self.not_attempted = not_attempted


def prepare_target(
    target: Target, artifact: Artifact, *, replace: bool = False
) -> Callable[[], None] | None:
    if target.provider == "forgejo":
        return Forgejo(target).prepare(artifact, replace=replace)
    if target.provider == "repka":
        return prepare_repka(target, artifact, replace=replace)
    if target.provider in ("github", "gitlab"):
        return prepare_forge(target, artifact, replace=replace)
    raise PublicationError(f"Unavailable provider: {target.provider}")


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
    *,
    stage: Callable[[str], AbstractContextManager] | None = None,
) -> Callable[[], None] | None:
    step = stage or (lambda _: nullcontext())
    details: list[str] = []
    with step("Verifying public QGIS release sources"):
        review_qgis(project, artifact, details.append, online=True)
    for line in details:
        report(line)
    for key, question in CHECKLIST.items():
        if not confirm(key, question):
            raise PublicationError(f"QGIS checklist not confirmed: {key}")
    with step("Checking the QGIS repository"):
        return prepare_qgis(artifact)


@contextmanager
def snapshot(
    project: ProjectContext,
    archive: Path | None,
    *,
    stage: Callable[[str], AbstractContextManager] | None = None,
) -> Iterator[Artifact]:
    """Validate a private copy and retain it if publication is partial."""
    step = stage or (lambda _: nullcontext())
    with TemporaryDirectory() as directory:
        validate_identity(project)
        root = Path(directory).resolve()
        if archive is None:
            with step(f"Building ZIP for {project.package_name}"):
                path = PluginPackager(project).pack_temporary(root)
        else:
            path = root / archive.name
            copyfile(archive, path)
        with step(f"Checking {path.name}"):
            artifact = check(project, path, publishing=True)
            # Adapters receive the working copy, never the recovery copy.
            reserve = root / "verified" / path.name
            reserve.parent.mkdir()
            copyfile(path, reserve)
            if sha256(reserve.read_bytes()).hexdigest() != artifact.digest:
                raise PublicationError(
                    "The publication snapshot changed after validation"
                )
        try:
            yield artifact
        except PartialPublication as error:
            error.digest = artifact.digest
            try:
                error.verified_archive = _retain_verified(project, reserve)
            except OSError as retention_error:
                raise error from retention_error
            raise


def _retain_verified(project: ProjectContext, reserve: Path) -> Path:
    """Keep the verified snapshot available after the publish context exits."""
    recovery = project.root / ".qgsmith" / "publication-recovery"
    recovery.mkdir(parents=True, exist_ok=True)
    directory = Path(mkdtemp(dir=recovery))
    target = directory / reserve.name
    try:
        copyfile(reserve, target)
    except OSError:
        target.unlink(missing_ok=True)
        directory.rmdir()
        raise
    return target


def publish(
    targets: list[Target],
    artifact: Artifact,
    prepare: Callable[[Target, Artifact], Callable[[], None] | None],
    report: Callable[[str], None],
    *,
    stage: Callable[[str], AbstractContextManager] | None = None,
) -> None:
    uploads = [(target, prepare(target, artifact)) for target in targets]
    for index, (target, upload) in enumerate(uploads):
        try:
            _publish_one(target, upload, report, stage)
        except RuntimeError as error:
            _report_failed_target(targets, index, report, error)
            raise


def _report_failed_target(
    targets: list[Target],
    index: int,
    report: Callable[[str], None],
    error: RuntimeError,
) -> None:
    remaining = [pending.name for pending in targets[index + 1 :]]
    for name in remaining:
        report(f"Not attempted: {name}")
    if index:
        raise PartialPublication(
            str(error),
            unconfirmed=targets[index].name,
            not_attempted=remaining,
        ) from error


def _publish_one(
    target: Target,
    upload: Callable[[], None] | None,
    report: Callable[[str], None],
    stage: Callable[[str], AbstractContextManager] | None,
) -> None:
    if upload is None:
        report(f"Skipped {target.name}: identical ZIP (SHA-256)")
        return
    if stage is None:
        report(f"Publishing to {target.name}")
        _upload(target, upload)
    else:
        with stage(f"Publishing to {target.name}"):
            _upload(target, upload)
    message = f"Published to {target.name}"
    if target.provider == "qgis":
        message = f"Submitted to {target.name}; check QGIS status"
    report(message)


def _upload(target: Target, upload: Callable[[], None]) -> None:
    try:
        upload()
    except KeyboardInterrupt as exc:
        raise PublicationError(
            f"{target.name}: publication not confirmed (interrupted); "
            "inspect the destination before retrying"
        ) from exc
    except Exception as exc:
        raise PublicationError(
            f"{target.name}: publication not confirmed; "
            "inspect the destination before retrying"
        ) from exc
