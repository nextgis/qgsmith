# SPDX-License-Identifier: GPL-2.0-or-later

"""Structurally merge the qgsmith pre-commit preset."""

import shutil
import subprocess
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path

import yaml

from qgsmith.infrastructure.filesystem.text import AtomicTextWriter

from .pre_commit_template import QGSMITH_REPOSITORIES


class PreCommitConfigError(ValueError):
    """Raised when a pre-commit YAML file is not a usable mapping."""


class PreCommitInstallationError(RuntimeError):
    """Raised when pre-commit hooks cannot be installed."""


class PreCommitHookInstaller:
    """Install pre-commit hooks in one configured project."""

    def __init__(
        self,
        project_root: Path,
        which: Callable[[str], str | None] = shutil.which,
        run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    ):
        self._project_root = project_root
        self._which = which
        self._run = run

    def install(self) -> None:
        """Install hooks using the pre-commit executable on PATH."""
        executable = self._which("pre-commit")
        if executable is None:
            raise PreCommitInstallationError(
                "pre-commit is not available on PATH"
            )
        try:
            result = self._run(
                [executable, "install"],
                cwd=self._project_root,
                check=False,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                text=True,
            )
        except OSError as error:
            raise PreCommitInstallationError(
                f"Could not start pre-commit: {error}"
            ) from error
        if result.returncode != 0:
            raise PreCommitInstallationError(
                f"pre-commit install failed (exit {result.returncode}); "
                "check the Git checkout and hook permissions"
            )


class PreCommitConfigurator:
    """Own structural merge of qgsmith's pinned pre-commit repositories."""

    def __init__(
        self, project_root: Path, writer: AtomicTextWriter | None = None
    ):
        self._path = project_root / ".pre-commit-config.yaml"
        self._writer = writer or AtomicTextWriter()

    def update(self) -> Path:
        """Write the pre-commit configuration without installing hooks."""
        self._writer.write(self.path, self.render())
        return self.path

    @property
    def path(self) -> Path:
        return self._path

    def render(self) -> str:
        """Merge the managed repositories without writing the YAML file."""
        existing_data = self._desired()
        return yaml.safe_dump(
            existing_data, sort_keys=False, allow_unicode=False
        )

    def configured(self) -> bool:
        """Compare managed settings independently of YAML formatting."""
        return self._read() == self._desired()

    def _desired(self) -> dict:
        existing_data = self._read()
        repositories = existing_data.get("repos")
        if repositories is None:
            repositories = []
            existing_data["repos"] = repositories
        if not isinstance(repositories, list):
            raise PreCommitConfigError(
                "The top-level 'repos' value must be a list"
            )

        for managed_repository in QGSMITH_REPOSITORIES:
            self._merge_repository(repositories, managed_repository)

        return existing_data

    def _read(self) -> dict[str, object]:
        if not self._path.exists():
            return {}
        try:
            parsed_data = yaml.safe_load(
                self._path.read_text(encoding="utf-8")
            )
        except yaml.YAMLError as error:
            raise PreCommitConfigError(
                f"Invalid YAML in {self._path}"
            ) from error
        if parsed_data is None:
            return {}
        if not isinstance(parsed_data, dict):
            raise PreCommitConfigError(
                "The pre-commit configuration must be a mapping"
            )
        return parsed_data

    @staticmethod
    def _merge_repository(
        repositories: list[object], managed_repository: dict[str, object]
    ) -> None:
        repository_url = PreCommitConfigurator._repository_url(
            managed_repository
        )
        existing_repository = next(
            (
                repository
                for repository in repositories
                if isinstance(repository, dict)
                and repository.get("repo") == repository_url
            ),
            None,
        )
        if existing_repository is None:
            repositories.append(deepcopy(managed_repository))
            return
        if not isinstance(existing_repository, dict):
            raise PreCommitConfigError(
                "Pre-commit repository must be a mapping"
            )
        if "rev" in managed_repository:
            existing_repository["rev"] = managed_repository["rev"]
        existing_hooks = PreCommitConfigurator._hooks(
            existing_repository, repository_url
        )
        for managed_hook in PreCommitConfigurator._managed_hooks(
            managed_repository
        ):
            PreCommitConfigurator._merge_hook(existing_hooks, managed_hook)

    @staticmethod
    def _repository_url(managed_repository: dict[str, object]) -> str:
        repository_url = managed_repository.get("repo")
        if not isinstance(repository_url, str):
            raise PreCommitConfigError(
                "qgsmith repository must have a string URL"
            )
        return repository_url

    @staticmethod
    def _hooks(
        repository: dict[str, object], repository_url: str
    ) -> list[object]:
        existing_hooks = repository.get("hooks")
        if existing_hooks is None:
            existing_hooks = []
            repository["hooks"] = existing_hooks
        if not isinstance(existing_hooks, list):
            raise PreCommitConfigError(
                f"Hooks for {repository_url} must be a list"
            )
        return existing_hooks

    @staticmethod
    def _managed_hooks(
        managed_repository: dict[str, object],
    ) -> list[dict[str, object]]:
        managed_hooks = managed_repository.get("hooks")
        if not isinstance(managed_hooks, list) or not all(
            isinstance(hook, dict) for hook in managed_hooks
        ):
            raise PreCommitConfigError(
                "qgsmith repository hooks must be mappings"
            )
        return managed_hooks

    @staticmethod
    def _merge_hook(
        existing_hooks: list[object], managed_hook: dict[str, object]
    ) -> None:
        hook_id = managed_hook.get("id")
        if not isinstance(hook_id, str):
            raise PreCommitConfigError("qgsmith hook must have a string id")
        existing_hook = next(
            (
                hook
                for hook in existing_hooks
                if isinstance(hook, dict) and hook.get("id") == hook_id
            ),
            None,
        )
        if existing_hook is None:
            existing_hooks.append(deepcopy(managed_hook))
            return
        if hook_id == "check-json" and "exclude" in managed_hook:
            PreCommitConfigurator._merge_check_json_exclude(
                existing_hook, managed_hook["exclude"]
            )

    @staticmethod
    def _merge_check_json_exclude(
        hook: dict[object, object], managed_exclude: object
    ) -> None:
        if not isinstance(managed_exclude, str):
            raise PreCommitConfigError(
                "qgsmith check-json exclusion is invalid"
            )
        existing_exclude = hook.get("exclude")
        if existing_exclude is None:
            hook["exclude"] = managed_exclude
        elif not isinstance(existing_exclude, str):
            raise PreCommitConfigError("check-json exclusion must be a string")
        elif managed_exclude not in existing_exclude:
            hook["exclude"] = f"(?:{existing_exclude})|(?:{managed_exclude})"
