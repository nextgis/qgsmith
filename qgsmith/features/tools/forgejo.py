# SPDX-License-Identifier: GPL-2.0-or-later

"""Generate a standalone Forgejo workflow for supported QGIS lines."""

from pathlib import Path

from tomlkit import parse

from qgsmith.features.build.versions import qgis_bounds
from qgsmith.features.project.context import ProjectContext


class ForgejoWorkflow:
    """Render independent jobs sharing one checked ZIP and its digest."""

    path = Path(".forgejo/workflows/plugin.yml")

    def __init__(self, project: ProjectContext):
        self.project = project

    def _images(self) -> list[str]:
        low, high = qgis_bounds(
            self.project.qgsmith_settings.get("requires-qgis", "")
        )
        minimum = tuple(map(int, low.split(".")))
        maximum = tuple(map(int, high.split(".")))
        images = [
            f"{major}.{minor}"
            for major, minor in ((3, 44), (4, 4))
            if minimum[:2] <= (major, minor) <= maximum[:2]
        ]
        if not images:
            raise ValueError(
                "No Forgejo image matches requires-qgis (3.44 or 4.4)"
            )
        return images

    def render(self, *, release: bool) -> str:
        """Use a tag trigger only for an explicitly selected Forgejo target."""
        images = self._images()
        if release:
            target = self.project.settings("publish").get("forgejo", {})
            if (
                not isinstance(target, dict)
                or target.get("provider") != "forgejo"
                or not target.get("server")
                or not target.get("repository")
                or target.get("tag", "v{version}") != "v{version}"
            ):
                raise ValueError(
                    "Configure tool.qgsmith.publish.forgejo with "
                    "server, repository and v{version} tags"
                )
        unit = (
            "          .venv/bin/python -m pytest -q tests\n"
            if self._tests("tests")
            else ""
        )
        extra = " integration" if self._tests("integration") else ""
        template = (
            Path(__file__).with_name("forgejo.yml.in").read_text("utf-8")
        )
        workflow, publish = template.split("# RELEASE JOB\n")
        if release:
            workflow += publish
        return (
            workflow.replace("@IMAGE@", images[0])
            .replace("@MATRIX@", str(images))
            .replace("@TAGS@", "    tags: ['v*']\n" if release else "")
            .replace("@UNIT@", unit)
            .replace("@EXTRA@", extra)
            .replace(
                "@MODE@",
                '          case "$GITHUB_REF" in '
                "refs/tags/v*) mode=--release ;; esac\n"
                if release
                else "",
            )
            .replace(
                "@LINT@",
                "          .venv/bin/ruff check .\n"
                "          .venv/bin/ruff format --check .\n"
                if self._ruff()
                else "",
            )
            .rstrip()
            + "\n"
        )

    @property
    def paths(self) -> tuple[Path, Path, Path]:
        root = self.project.root
        return (
            root / self.path,
            root / ".forgejo/setup.sh",
            root / ".forgejo/install.sh",
        )

    def files(self, *, release: bool) -> dict[Path, str]:
        workflow, setup_path, install_path = self.paths
        setup = (
            Path(__file__).with_name("forgejo-setup.sh.in").read_text("utf-8")
        )
        if self._ruff():
            setup += (
                'if [ "$1" = build ]; then .qgsmith/uv pip install ruff; fi\n'
            )
        return {
            workflow: self.render(release=release),
            setup_path: setup,
            install_path: Path(__file__)
            .with_name("forgejo-install.sh.in")
            .read_text("utf-8"),
        }

    def _ruff(self) -> bool:
        root = self.project.root
        config = parse((root / "pyproject.toml").read_text("utf-8"))
        return "ruff" in config.get("tool", {}) or any(
            (root / name).is_file() for name in ("ruff.toml", ".ruff.toml")
        )

    def _tests(self, directory: str) -> bool:
        root = self.project.root / directory
        return any(root.rglob("test_*.py")) or any(root.rglob("*_test.py"))
