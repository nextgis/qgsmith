from pathlib import Path
from typing import cast

import pytest
import tomlkit
import yaml

from qgsmith.features.config.pre_commit import PreCommitConfigurator
from qgsmith.features.config.pre_commit_template import (
    DETECT_SECRETS_REVISION,
    PRE_COMMIT_HOOKS_REVISION,
    QGSMITH_REPOSITORIES,
    RUFF_PRE_COMMIT_REVISION,
)
from qgsmith.features.config.ruff import RuffConfigError


def test_base_pre_commit_preset() -> None:
    repositories = {
        repository["repo"]: repository for repository in QGSMITH_REPOSITORIES
    }
    hooks_repository = repositories[
        "https://github.com/pre-commit/pre-commit-hooks"
    ]
    ruff_repository = repositories[
        "https://github.com/astral-sh/ruff-pre-commit"
    ]
    secrets_repository = repositories["https://github.com/Yelp/detect-secrets"]
    local_repository = repositories["local"]
    hooks = cast(list[dict[str, object]], hooks_repository["hooks"])

    assert hooks_repository["rev"] == PRE_COMMIT_HOOKS_REVISION == "v6.0.0"
    assert [hook["id"] for hook in hooks] == [
        "check-added-large-files",
        "check-case-conflict",
        "check-json",
        "check-merge-conflict",
        "check-toml",
        "check-yaml",
        "end-of-file-fixer",
        "mixed-line-ending",
        "trailing-whitespace",
    ]
    assert hooks[2]["exclude"] == "(^|/)\\.vscode/.*\\.json$"
    assert hooks[7]["args"] == ["--fix=lf"]
    assert ruff_repository["rev"] == RUFF_PRE_COMMIT_REVISION == "v0.16.5"
    assert ruff_repository["hooks"] == [
        {"id": "ruff-check", "args": ["--fix"]},
        {"id": "ruff-format"},
    ]
    assert secrets_repository["rev"] == DETECT_SECRETS_REVISION == "v1.5.0"
    assert secrets_repository["hooks"] == [
        {
            "id": "detect-secrets",
            "args": ["--disable-plugin", "IPPublicDetector"],
            "exclude": "(^|/)metadata\\.txt$|(^|/)\\.secrets\\.baseline$",
        }
    ]
    assert local_repository["hooks"] == [
        {
            "id": "qgis-plugin-suspicious-files",
            "name": "Check QGIS plugin generated and binary files",
            "language": "fail",
            "entry": (
                "Generated Qt artifacts or native binaries "
                "must not be committed."
            ),
            "files": (
                "(?i)(\\.(exe|dll|so|dylib|qm)$|(?:^|/)(?:rc|[^/]+_rc)\\.py$)"
            ),
        }
    ]


def test_pre_commit_create_and_idempotent_update(tmp_path: Path) -> None:
    configurator = PreCommitConfigurator(tmp_path)
    pre_commit_path, pyproject_path = configurator.update()
    first_content = (tmp_path / ".pre-commit-config.yaml").read_text(
        encoding="utf-8"
    )
    configurator.update()
    config = yaml.safe_load(first_content)

    assert (tmp_path / ".pre-commit-config.yaml").read_text(
        encoding="utf-8"
    ) == first_content
    assert config["repos"][0]["rev"] == PRE_COMMIT_HOOKS_REVISION
    assert config["repos"][1]["rev"] == RUFF_PRE_COMMIT_REVISION
    assert pre_commit_path == tmp_path / ".pre-commit-config.yaml"
    assert pyproject_path == tmp_path / "pyproject.toml"


def test_pre_commit_merges_qgsmith_ruff_profile_without_resetting_pyproject(
    tmp_path: Path,
) -> None:
    pyproject_path = tmp_path / "pyproject.toml"
    pyproject_path.write_text(
        "[project]\n"
        "name = 'user-plugin'\n"
        "\n"
        "[tool.pytest.ini_options]\n"
        "testpaths = ['tests']\n"
        "\n"
        "[tool.ruff]\n"
        "line-length = 120\n"
        "\n"
        "[tool.ruff.lint]\n"
        "ignore = ['E501']\n"
        "\n"
        "[tool.ruff.lint.flake8-tidy-imports.banned-api]\n"
        "PyQt5 = { msg = 'old qgsmith ban' }\n"
        "PyQt6 = { msg = 'old qgsmith ban' }\n"
        "custom = { msg = 'user-owned ban' }\n",
        encoding="utf-8",
    )

    PreCommitConfigurator(tmp_path).update()
    configuration = tomlkit.parse(pyproject_path.read_text(encoding="utf-8"))
    ruff = configuration["tool"]["ruff"]

    assert configuration["project"]["name"] == "user-plugin"
    assert configuration["tool"]["pytest"]["ini_options"] == {
        "testpaths": ["tests"]
    }
    assert ruff["target-version"] == "py37"
    assert ruff["line-length"] == 79
    assert ruff["lint"]["ignore"] == ["E501"]
    assert ruff["lint"]["mccabe"] == {"max-complexity": 10}
    banned_api = ruff["lint"]["flake8-tidy-imports"]["banned-api"]
    assert banned_api["custom"] == {"msg": "user-owned ban"}
    assert banned_api["PyQt5"] == {"msg": "Import from qgis.PyQt."}
    assert banned_api["PyQt6.QtCore"] == {
        "msg": "Import from qgis.PyQt.QtCore."
    }
    assert ruff["format"] == {
        "quote-style": "double",
        "indent-style": "space",
        "line-ending": "lf",
        "skip-magic-trailing-comma": False,
        "docstring-code-format": True,
    }


def test_pre_commit_preserves_user_settings_repositories_hooks_and_args(
    tmp_path: Path,
) -> None:
    path = tmp_path / ".pre-commit-config.yaml"
    path.write_text(
        "default_language_version:\n"
        "  python: python3.12\n"
        "repos:\n"
        "  - repo: https://github.com/pre-commit/pre-commit-hooks\n"
        "    rev: old\n"
        "    hooks:\n"
        "      - id: check-yaml\n"
        "        args: [--unsafe]\n"
        "      - id: custom-hook\n"
        "        args: [--custom]\n"
        "  - repo: local\n"
        "    hooks:\n"
        "      - id: my-hook\n"
        "        entry: my-command\n"
        "        language: system\n",
        encoding="utf-8",
    )

    PreCommitConfigurator(tmp_path).update()
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    hooks_repository = config["repos"][0]

    assert config["default_language_version"] == {"python": "python3.12"}
    assert hooks_repository["rev"] == PRE_COMMIT_HOOKS_REVISION
    assert next(
        hook
        for hook in hooks_repository["hooks"]
        if hook["id"] == "check-yaml"
    )["args"] == ["--unsafe"]
    assert next(
        hook
        for hook in hooks_repository["hooks"]
        if hook["id"] == "custom-hook"
    )["args"] == ["--custom"]
    assert config["repos"][1]["repo"] == "local"


def test_pre_commit_validates_ruff_before_writing(
    tmp_path: Path,
) -> None:
    pre_commit_path = tmp_path / ".pre-commit-config.yaml"
    pre_commit_path.write_text("repos: []\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        "[tool]\nruff = 'invalid'\n", encoding="utf-8"
    )

    with pytest.raises(RuffConfigError, match="must be a table"):
        PreCommitConfigurator(tmp_path).update()

    assert pre_commit_path.read_text(encoding="utf-8") == "repos: []\n"


def test_pre_commit_preserves_check_json_exclusions(tmp_path: Path) -> None:
    pre_commit_path = tmp_path / ".pre-commit-config.yaml"
    pre_commit_path.write_text(
        "repos:\n"
        "  - repo: https://github.com/pre-commit/pre-commit-hooks\n"
        "    rev: old\n"
        "    hooks:\n"
        "      - id: check-json\n"
        "        exclude: user-generated/\n",
        encoding="utf-8",
    )

    PreCommitConfigurator(tmp_path).update()
    configuration = yaml.safe_load(pre_commit_path.read_text(encoding="utf-8"))
    hook = configuration["repos"][0]["hooks"][0]

    assert hook["exclude"] == (
        "(?:user-generated/)|(?:(^|/)\\.vscode/.*\\.json$)"
    )
