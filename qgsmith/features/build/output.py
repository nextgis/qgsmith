# SPDX-License-Identifier: GPL-2.0-or-later

import os
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from qgsmith.features.project.clean import ProjectCleaner
from qgsmith.features.project.context import ProjectContext
from qgsmith.features.project.editable_targets import EditableTargets
from qgsmith.infrastructure.filesystem.atomic import CommitError

from ._generation import Generation
from .builder import BuildError, BuildResult, PluginBuilder
from .destination import check_package_destination
from .publication import BuildPublication


class BuildCommitError(BuildError):
    """A build failed while publishing the reported files."""

    def __init__(self, error: CommitError):
        super().__init__(str(error))
        self.updated = error.updated


class CleanBuildError(BuildError):
    """Report files removed or published before a clean build failed."""

    def __init__(self, error: BaseException, removed: list[Path]):
        super().__init__(str(error) or "Build interrupted")
        self.removed = removed
        self.updated = error.updated if isinstance(error, CommitError) else []


class BuildDirectory:
    """Publish the build payload and keep it locked while it is consumed."""

    def __init__(self, project: ProjectContext, output: Path | None = None):
        self._project = project
        self.root = (
            Path(os.path.abspath(output))
            if output is not None
            else project.output_directory("build", "build")
        )

    def build(
        self,
        *,
        release: bool = False,
        force: bool = False,
        clean: bool = False,
        check_inputs: Callable[[frozenset[Path]], None] | None = None,
    ) -> tuple[BuildResult, Path]:
        """Publish the shared payload and return its manifest and root.

        :param force: Run generators again, preserving ownership checks.
        :param clean: Remove only verified build files before generation.
        :param check_inputs: Reject unsuitable inputs before publication.
        """
        try:
            with self.prepared(
                release=release,
                force=force,
                clean=clean,
                check_inputs=check_inputs,
            ) as result:
                return result, self.root
        except CommitError as error:
            raise BuildCommitError(error) from error
        except (ValueError, OSError) as error:
            raise BuildError(str(error)) from error

    @contextmanager
    def prepared(
        self,
        *,
        release_notes: bool = False,
        release: bool = False,
        force: bool = False,
        clean: bool = False,
        check_inputs: Callable[[frozenset[Path]], None] | None = None,
        before_publish: Callable[[], None] | None = None,
    ) -> Iterator[BuildResult]:
        """Publish the payload and hold the build lock while consuming it.

        :param force: Bypass generator reuse, preserving ownership checks.
        :param clean: Remove only verified build files before generation.
        :param check_inputs: Additional input validation for consumers.
        :param before_publish: Validate the consumer after generation.
        """
        self._check_output()
        publication = BuildPublication(self._project, self.root)
        builder = PluginBuilder(self._project)
        removed: list[Path] = []
        preserved: set[Path] = set()
        editable = EditableTargets(self._project.root)

        with ExitStack() as stack, self._report_clean_failure(removed):
            # Validate the input set before creating the lock file. A fresh
            # build can finish compilation before creating any output at all.
            locked = False

            def clean_outputs(inputs: set[Path]) -> None:
                if not locked:
                    return
                cleaner = ProjectCleaner(self._project, build_output=self.root)
                result = cleaner.clean_build_locked(inputs)
                removed.extend(entry.path for entry in result.removed)
                preserved.update(entry.path for entry in result.skipped)
                if result.failed:
                    details = "; ".join(
                        f"{item.path}: {item.reason}" for item in result.failed
                    )
                    raise BuildError(
                        f"Could not clean build outputs: {details}"
                    )

            generation = Generation(
                self._project,
                publication,
                reuse=False,
                before_generation=clean_outputs if clean else None,
            )

            def guard(inputs: frozenset[Path]) -> None:
                nonlocal locked
                publication.check_inputs(inputs)
                if check_inputs is not None:
                    check_inputs(inputs)
                if not locked and publication.has_state():
                    stack.enter_context(editable.locked())
                    preserved.update(editable.read())
                    stack.enter_context(publication.locked())
                    locked = True
                    generation.reuse = not (force or clean)

            result = builder.build(
                release_notes=release_notes,
                release=release,
                output=self.root,
                check_inputs=guard,
                generation=generation,
            )
            if before_publish is not None:
                before_publish()
            if not locked:
                stack.enter_context(editable.locked())
                preserved.update(editable.read())
                stack.enter_context(publication.locked())
            generation.verify_inputs()
            self._publish(publication, result, generation, preserved)
            yield result

    @staticmethod
    @contextmanager
    def _report_clean_failure(removed: list[Path]) -> Iterator[None]:
        try:
            yield
        except (
            BuildError,
            ValueError,
            OSError,
            RuntimeError,
            KeyboardInterrupt,
        ) as error:
            if removed:
                raise CleanBuildError(error, removed) from error
            raise

    @staticmethod
    def _publish(
        publication: BuildPublication,
        result: BuildResult,
        generation: Generation,
        preserved: set[Path],
    ) -> None:
        payload = {
            path: source.read_bytes()
            for path, source in result.mapping.items()
        }
        payload.update(result.generated())
        publication.publish(
            payload,
            inputs=result.inputs,
            prune=True,
            fingerprints=generation.fingerprints,
            preserve=preserved,
        )

    def _check_output(self) -> None:
        try:
            check_package_destination(
                self._project,
                self.root / self._project.package_name,
                label="Build",
            )
        except ValueError as error:
            raise BuildError(str(error)) from error
