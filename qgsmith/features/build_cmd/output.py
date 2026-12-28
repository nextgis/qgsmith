import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from qgsmith.project.context import ProjectContext
from qgsmith.project.paths import reject_python_cache

from .builder import BuildError, BuildResult, PluginBuilder
from .publication import BuildPublication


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
        plugin = self.root / self._project.package_name
        reject_python_cache(plugin)
        source = self._project.source_root
        nested_output = plugin.is_relative_to(source)
        if source.is_relative_to(plugin) or (
            nested_output and source != self._project.root
        ):
            raise BuildError(f"Build output overlaps plugin sources: {plugin}")
        for parent in (self.root, *self.root.parents):
            if (parent / "pyvenv.cfg").is_file():
                raise BuildError(
                    f"Build output is inside a Python environment: {parent}"
                )
