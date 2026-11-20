from pathlib import Path

import pytest

from qgsmith.project.context import ProjectLocator, ProjectNotFoundError


def test_discovers_closest_project_context(tmp_path: Path) -> None:
    project_root = tmp_path / "project"
    nested_directory = project_root / "src" / "example" / "nested"
    nested_directory.mkdir(parents=True)
    (project_root / "pyproject.toml").write_text(
        "[project]\nname = 'example'\n", encoding="utf-8"
    )

    context = ProjectLocator().discover(nested_directory)

    assert context.root == project_root
    assert context.source_root == project_root / "src" / "example"
    assert context.workspace_source_path == "${workspaceFolder}/src"


def test_uses_src_directory_when_src_package_is_absent(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'example'\n", encoding="utf-8"
    )
    (tmp_path / "src").mkdir()

    context = ProjectLocator().discover(tmp_path)

    assert context.source_root == tmp_path / "src"
    assert context.workspace_source_path == "${workspaceFolder}/src"


def test_uses_package_directory_when_src_directory_is_absent(
    tmp_path: Path,
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'example'\n", encoding="utf-8"
    )
    (tmp_path / "example").mkdir()

    context = ProjectLocator().discover(tmp_path)

    assert context.source_root == tmp_path / "example"
    assert context.workspace_source_path == "${workspaceFolder}"


def test_uses_project_root_when_no_source_directory_is_present(
    tmp_path: Path,
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'example'\n", encoding="utf-8"
    )

    context = ProjectLocator().discover(tmp_path)

    assert context.source_root == tmp_path
    assert context.workspace_source_path == "${workspaceFolder}"


def test_rejects_project_without_name(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[build-system]\n", encoding="utf-8"
    )

    with pytest.raises(ProjectNotFoundError, match="project.*name"):
        ProjectLocator().discover(tmp_path)
