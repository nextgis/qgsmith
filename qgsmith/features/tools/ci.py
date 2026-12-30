# SPDX-License-Identifier: GPL-2.0-or-later

"""Generate standalone plugin workflows for supported QGIS lines."""

from pathlib import Path

from tomlkit import parse

from qgsmith.features.build.versions import qgis_bounds
from qgsmith.features.project.context import ProjectContext


class PluginWorkflow:
    """Render independent jobs sharing one checked ZIP and its digest."""

    workflows = {
        "forgejo": Path(".forgejo/workflows/plugin.yml"),
        "github": Path(".github/workflows/plugin.yml"),
        "gitlab": Path(".gitlab-ci.yml"),
    }

    def __init__(self, project: ProjectContext, provider: str):
        self.project = project
        self.provider = provider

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
            raise ValueError("No CI image matches requires-qgis (3.44 or 4.4)")
        return images

    def render(self, *, release: bool) -> str:
        """Use a tag trigger only for an explicitly selected release target."""
        images = self._images()
        if release:
            target = self.project.settings("publish").get(self.provider, {})
            if (
                not isinstance(target, dict)
                or target.get("provider") != self.provider
                or (self.provider == "forgejo" and not target.get("server"))
                or not target.get("repository")
                or target.get(
                    "tag", "v{version}" if self.provider == "forgejo" else ""
                )
                != "v{version}"
            ):
                raise ValueError(
                    f"Configure tool.qgsmith.publish.{self.provider} with "
                    "repository and v{version} tags"
                )
        unit = (
            "          .venv/bin/python -m pytest -q tests\n"
            if self._tests("tests")
            else ""
        )
        extra = " integration" if self._tests("integration") else ""
        template = self._template()
        workflow, publish = template.split("# RELEASE JOB\n")
        if release:
            workflow += publish
        mode = (
            '          case "$GITHUB_REF" in '
            "refs/tags/v*) mode=--release ;; esac\n"
        )
        tags = "    tags: ['v*']\n"
        if self.provider == "gitlab":
            mode = (
                '          case "${CI_COMMIT_TAG:-}" in '
                "v*) mode=--release ;; esac\n"
            )
            tags = "    - if: '$CI_COMMIT_TAG =~ /^v/'\n"
        return (
            workflow.replace("@IMAGE@", images[0])
            .replace("@MATRIX@", str(images))
            .replace("@TAGS@", tags if release else "")
            .replace("@UNIT@", unit)
            .replace("@EXTRA@", extra)
            .replace("@MODE@", mode if release else "")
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

    def _template(self) -> str:
        if self.provider == "gitlab":
            return Path(__file__).with_name("gitlab.yml.in").read_text("utf-8")
        text = Path(__file__).with_name("actions.yml.in").read_text("utf-8")
        jobs, endings = text.split("# FORGEJO\n")
        fj, gh = endings.split("# GITHUB\n")
        github = self.provider == "github"
        base = "actions/" if github else "https://data.forgejo.org/actions/"
        checkout, upload, download = (
            (
                "34e114876b0b11c390a56381ad16ebd13914f8d5",
                "ea165f8d65b6e75b540449e92b4886f43607fa02",
                "d3f86a106a0bac45b974a628896c90dbdf5c8093",
            )
            if github
            else (
                "11d5960a326750d5838078e36cf38b85af677262",
                "ff15f0306b3f739f7b6fd43fb5d26cd321bd4de5",
                "9bc31d5ccc31df68ecc42ccf4149144866c47d8a",
            )
        )
        values = {
            "CHECKOUT": base + "checkout@" + checkout,
            "UPLOAD": base + "upload-artifact@" + upload,
            "DOWNLOAD": base + "download-artifact@" + download,
            "PROVIDER": self.provider,
            "RUNNER": "ubuntu-latest" if github else "docker",
            "PERMISSIONS": "permissions:\n  contents: read\n\n"
            if github
            else "",
            "WRITE": "    permissions:\n      contents: write\n"
            if github
            else "",
            "INDEX": "          PACKAGES_INDEX: ${{ vars.PACKAGES_INDEX }}\n"
            if github
            else "",
            "USER": "${{ vars.PACKAGES_USERNAME }}"
            if github
            else "${{ github.repository_owner }}",
            "CLI": "gh" if github else "curl",
        }
        for key, value in values.items():
            jobs = jobs.replace(f"@{key}@", value)
        return jobs + (gh if github else fj)

    @property
    def paths(self) -> tuple[Path, Path, Path]:
        root = self.project.root
        return (
            root / self.workflows[self.provider],
            root / f".{self.provider}/setup.sh",
            root / f".{self.provider}/install.sh",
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
            install_path: self._install(),
        }

    def _install(self) -> str:
        text = (
            Path(__file__)
            .with_name("forgejo-install.sh.in")
            .read_text("utf-8")
        )
        index = (
            'index="${GITHUB_SERVER_URL%/}/api/packages/'
            '$UV_INDEX_FORGEJO_USERNAME/pypi/simple"'
            if self.provider == "forgejo"
            else 'index="${PACKAGES_INDEX:?Set PACKAGES_INDEX}"\n'
            'case "$index" in https://*) ;; *) exit 1 ;; esac'
        )
        return text.replace("@INDEX@", index)

    def _ruff(self) -> bool:
        root = self.project.root
        config = parse((root / "pyproject.toml").read_text("utf-8"))
        return "ruff" in config.get("tool", {}) or any(
            (root / name).is_file() for name in ("ruff.toml", ".ruff.toml")
        )

    def _tests(self, directory: str) -> bool:
        root = self.project.root / directory
        return any(root.rglob("test_*.py")) or any(root.rglob("*_test.py"))
