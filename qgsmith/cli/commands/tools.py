import sys

import typer

from qgsmith.features.project.configuration import ConfigurationCache
from qgsmith.features.project.context import ProjectLocator
from qgsmith.features.tools.editor import QgisPythonEditorConfigurationFactory
from qgsmith.features.tools.gitignore import (
    GithubGitignoreSource,
    GitignoreConfigurator,
)
from qgsmith.features.tools.pre_commit import (
    PreCommitConfigurator,
    PreCommitHookInstaller,
)
from qgsmith.features.tools.vscode import (
    QgisEnvironmentSelector,
    VscodeConfigurator,
)


def configure_pre_commit(
    install: bool | None = typer.Option(
        None,
        "--install/--no-install",
        help="Install pre-commit hooks after updating configuration.",
    ),
) -> None:
    """Configure pre-commit, Ruff, and optionally install project hooks."""
    project = ProjectLocator().discover()
    gitignore = GitignoreConfigurator(project.root, GithubGitignoreSource())
    gitignore_content = gitignore.render()
    config_path, pyproject_path = PreCommitConfigurator(project.root).update()
    gitignore_path = gitignore.write(gitignore_content)
    typer.echo(f"Updated {gitignore_path}")
    typer.echo(f"Updated {config_path}")
    typer.echo(f"Updated {pyproject_path}")
    installer = PreCommitHookInstaller(project.root)
    if install is True:
        installer.install()
        typer.echo("Installed pre-commit hooks.")
    elif install is None and sys.stdin.isatty() and installer.is_available():
        if typer.confirm("Install pre-commit hooks now?", default=True):
            installer.install()
            typer.echo("Installed pre-commit hooks.")
        else:
            typer.echo("Run `pre-commit install` to install hooks later.")
    elif install is not False:
        if installer.is_available():
            typer.echo("Run `pre-commit install` to install hooks.")
        else:
            typer.echo(
                "pre-commit is not available on PATH. Install it, then run "
                "`pre-commit install`."
            )


def configure_vscode(
    environment: str | None = typer.Option(
        None,
        "--environment",
        "-e",
        help="Cached environment number (1-based) or QGIS executable path.",
    ),
) -> None:
    """Configure VS Code for a cached runtime and qgsmith gitignore block."""
    project = ProjectLocator().discover()
    configuration = ConfigurationCache(project.root).read()
    environments = configuration.discovered
    if not environments:
        raise RuntimeError(
            "No QGIS environments found; run `qgsmith init` or "
            "`qgsmith qgis detect` first"
        )
    selected_environment = QgisEnvironmentSelector(environments).select(
        environment
    )
    gitignore = GitignoreConfigurator(project.root, GithubGitignoreSource())
    gitignore_content = gitignore.render()
    settings_path, launch_path = VscodeConfigurator(project).update(
        QgisPythonEditorConfigurationFactory(project).create(
            selected_environment
        )
    )
    gitignore_path = gitignore.write(gitignore_content)
    typer.echo(f"Updated {gitignore_path}")
    typer.echo(f"Updated {settings_path}")
    typer.echo(f"Updated {launch_path}")
