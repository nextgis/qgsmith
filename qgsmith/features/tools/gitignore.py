# SPDX-License-Identifier: GPL-2.0-or-later

"""Generate the qgsmith-owned portion of a project's .gitignore."""

from abc import ABC, abstractmethod
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

from qgsmith.infrastructure.filesystem.text import AtomicTextWriter

from .managed_text import ManagedTextBlock


class GitignoreDownloadError(RuntimeError):
    """An upstream template could not be retrieved or decoded."""


class GitignoreTemplateSource(ABC):
    """Fetch upstream gitignore template text."""

    @abstractmethod
    def fetch(self, template_name: str) -> str:
        """Return one upstream template's contents."""


class GithubGitignoreSource(GitignoreTemplateSource):
    """Download templates from github/github/gitignore."""

    base_url = "https://raw.githubusercontent.com/github/gitignore/main"

    def fetch(self, template_name: str) -> str:
        """Download a root-level upstream template."""
        url = f"{self.base_url}/{template_name}"
        try:
            with urlopen(url, timeout=15) as response:  # noqa: S310 - fixed upstream URL
                return response.read().decode("utf-8").strip()
        except HTTPError as error:
            raise GitignoreDownloadError(
                f"Could not download {template_name}: HTTP {error.code}"
            ) from error
        except (OSError, HTTPException, UnicodeDecodeError) as error:
            raise GitignoreDownloadError(
                f"Could not download {template_name} from github/gitignore: "
                "check network access and template encoding"
            ) from error


class GitignoreConfigurator:
    """Own the qgsmith-managed block in a project's .gitignore."""

    def __init__(
        self,
        project_root: Path,
        source: GitignoreTemplateSource,
        writer: AtomicTextWriter | None = None,
    ):
        self._path = project_root / ".gitignore"
        self._source = source
        self._writer = writer or AtomicTextWriter()
        self._managed_block = ManagedTextBlock("qgsmith: gitignore")

    def update(self) -> Path:
        """Update the block after both templates download successfully."""
        return self.write(self.render())

    @property
    def path(self) -> Path:
        return self._path

    def configured(self) -> bool:
        """Check the local managed block without downloading templates."""
        if not self.path.is_file():
            return False
        lines = self.path.read_text(encoding="utf-8").splitlines()
        start, end = (
            self._managed_block.start_marker,
            self._managed_block.end_marker,
        )
        if start not in lines and end not in lines:
            return False
        if (
            lines.count(start) != 1
            or lines.count(end) != 1
            or lines.index(start) >= lines.index(end)
        ):
            raise ValueError(f"Malformed managed block in {self.path}")
        return ".qgsmith/" in lines[lines.index(start) + 1 : lines.index(end)]

    def render(self) -> str:
        """Build the updated content without replacing the project file."""
        python_template = self._source.fetch("Python.gitignore")
        qt_template = self._source.fetch("Qt.gitignore")
        managed_content = (
            f"# Python\n{python_template}\n\n# Qt\n{qt_template}"
            "\n\n# qgsmith\n.qgsmith/"
        )
        existing_content = (
            self._path.read_text(encoding="utf-8")
            if self._path.exists()
            else ""
        )
        updated_content = self._managed_block.replace(
            existing_content, managed_content
        )
        return updated_content

    def write(self, content: str) -> Path:
        """Replace the project .gitignore with previously rendered content."""
        self._writer.write(self._path, content)
        return self._path
