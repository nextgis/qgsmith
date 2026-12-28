import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from qgsmith.features.project.context import ProjectContext
from qgsmith.infrastructure.filesystem.atomic import CommitError

from .builder import BuildError, BuildResult, PluginBuilder
from .destination import check_package_destination
from .publication import BuildPublication


class BuildCommitError(BuildError):
    """A build failed while publishing the reported files."""

    def __init__(self, error: CommitError):
        super().__init__(str(error))
        self.updated = error.updated


class BuildDirectory:
    """Publish the build payload and keep it locked while it is consumed."""

    def __init__(self, project: ProjectContext, output: Path | None = None):
        self._project = project
        self.root = (
            Path(os.path.abspath(output))
            if output is not None
            else project.output_directory("build", "build")
        )

    def build(self, *, release: bool = False) -> tuple[BuildResult, Path]:
        """Build and write a payload; return its manifest and output root."""
        try:
            with self.prepared(release=release) as result:
                return result, self.root
        except CommitError as error:
            raise BuildCommitError(error) from error
        except (ValueError, OSError) as error:
            raise BuildError(str(error)) from error

    @contextmanager
    def prepared(
        self,
        *,
        release: bool = False,
        check_inputs: Callable[[frozenset[Path]], None] | None = None,
    ) -> Iterator[BuildResult]:
        """Validate inputs, publish the payload, and hold the build lock."""
        self._check_output()
        result = PluginBuilder(self._project).build(
            release=release, output=self.root, check_inputs=check_inputs
        )
        publication = BuildPublication(self._project, self.root)
        if publication.lock_path in {path.resolve() for path in result.inputs}:
            raise BuildError(
                f"Build lock conflicts with an input: {publication.lock_path}"
            )
        with publication.locked():
            payload = {
                path: source.read_bytes()
                for path, source in result.mapping.items()
            }
            payload.update(result.generated())
            publication.publish(payload, inputs=result.inputs, prune=True)
            yield result

    def _check_output(self) -> None:
        try:
            check_package_destination(
                self._project,
                self.root / self._project.package_name,
                label="Build",
            )
        except ValueError as error:
            raise BuildError(str(error)) from error
