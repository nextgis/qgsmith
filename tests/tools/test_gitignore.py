# SPDX-License-Identifier: GPL-2.0-or-later

from pathlib import Path

import pytest

from qgsmith.features.tools.gitignore import (
    GitignoreConfigurator,
    GitignoreTemplateSource,
)


class _Templates(GitignoreTemplateSource):
    def __init__(self, python: str = "__pycache__/", qt: str = "*.pro.user"):
        self.python = python
        self.qt = qt

    def fetch(self, template_name: str) -> str:
        return self.python if template_name == "Python.gitignore" else self.qt


def test_gitignore_create_and_idempotent_update(tmp_path: Path) -> None:
    source = _Templates()

    configurator = GitignoreConfigurator(tmp_path, source)
    configurator.update()
    initial_content = (tmp_path / ".gitignore").read_text(encoding="utf-8")
    configurator.update()

    assert (tmp_path / ".gitignore").read_text(
        encoding="utf-8"
    ) == initial_content
    assert "# >>> qgsmith: gitignore >>>" in initial_content
    assert "# Python\n__pycache__/" in initial_content
    assert "# Qt\n*.pro.user" in initial_content
    assert ".qgsmith/" in initial_content


def test_gitignore_preserves_user_content_and_refreshes_only_managed_block(
    tmp_path: Path,
) -> None:
    path = tmp_path / ".gitignore"
    path.write_text("custom-file\n", encoding="utf-8")
    GitignoreConfigurator(
        tmp_path, _Templates(python="old-python", qt="old-qt")
    ).update()

    GitignoreConfigurator(
        tmp_path, _Templates(python="new-python", qt="new-qt")
    ).update()

    content = path.read_text(encoding="utf-8")
    assert content.startswith("custom-file\n")
    assert content.count("# >>> qgsmith: gitignore >>>") == 1
    assert "new-python" in content
    assert "old-python" not in content


def test_failed_download_does_not_damage_existing_gitignore(
    tmp_path: Path,
) -> None:
    path = tmp_path / ".gitignore"
    path.write_text("custom-file\n", encoding="utf-8")

    class _FailingTemplates(GitignoreTemplateSource):
        def fetch(self, template_name: str) -> str:
            raise RuntimeError("network unavailable")

    with pytest.raises(RuntimeError, match="network unavailable"):
        GitignoreConfigurator(tmp_path, _FailingTemplates()).update()

    assert path.read_text(encoding="utf-8") == "custom-file\n"
