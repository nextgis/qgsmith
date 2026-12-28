"""The thin Typer adapter for qgsmith features."""

import sys
from pathlib import Path
from typing import Annotated

import typer
from tomlkit.exceptions import TOMLKitError

from qgsmith.cli.i18n import app as i18n_app
from qgsmith.features.check import check
from qgsmith.features.config.configuration import ConfigurationCache
from qgsmith.features.config.editor import QgisPythonEditorConfigurationFactory
from qgsmith.features.config.gitignore import (
    GithubGitignoreSource,
    GitignoreConfigurator,
)
from qgsmith.features.config.initializer import (
    InitError,
    InitOptions,
    ProjectConfigurator,
)
from qgsmith.features.config.pre_commit import (
    PreCommitConfigurator,
    PreCommitHookInstaller,
)
from qgsmith.features.config.vscode import (
    QgisEnvironmentSelector,
    VscodeConfigurator,
)
from qgsmith.features.forms.compiler import stage_forms
from qgsmith.features.install.installer import (
    InstallOptions,
    PluginInstaller,
)
from qgsmith.features.install.profiles import QgisDistribution
from qgsmith.features.pack.packager import PackOptions, PluginPackager
from qgsmith.features.publish.plan import plan
from qgsmith.features.publish.policy import CHECKLIST
from qgsmith.features.publish.service import (
    prepare_submission,
    prepare_target,
    publish,
    review_qgis,
    snapshot,
)
from qgsmith.features.qgis.discovery.providers import (
    QgisDiscoveryProviderFactory,
)
from qgsmith.features.qgis.probe import QgisProbe
from qgsmith.features.qgis.service import QgisDiscoveryService
from qgsmith.features.scaffold.initializer import (
    CreateOptions,
    ProjectInitializer,
)
from qgsmith.project.context import ProjectLocator, ProjectNotFoundError

_CONTEXT_SETTINGS = {"help_option_names": ["-h", "--help"]}

app = typer.Typer(
    help="QGIS plugin development helper.",
    no_args_is_help=True,
    context_settings=_CONTEXT_SETTINGS,
)
qgis_app = typer.Typer(
    help="Discover and inspect QGIS runtimes.",
    no_args_is_help=True,
    context_settings=_CONTEXT_SETTINGS,
)
config_app = typer.Typer(
    help="Configure project development tools.",
    no_args_is_help=True,
    context_settings=_CONTEXT_SETTINGS,
)
app.add_typer(qgis_app, name="qgis")
app.add_typer(config_app, name="config")
app.add_typer(i18n_app, name="i18n")
forms_app = typer.Typer(
    help="Compile Qt Designer forms.",
    no_args_is_help=True,
    context_settings=_CONTEXT_SETTINGS,
)
app.add_typer(forms_app, name="forms")


@forms_app.command("compile")
def compile_forms() -> None:
    """Generate configured Python modules under build/PROJECT."""
    try:
        paths = stage_forms(ProjectLocator().discover())
    except (ValueError, OSError, ProjectNotFoundError, TOMLKitError) as error:
        typer.echo(str(error), err=True)
        raise typer.Exit(1) from error
    if not paths:
        typer.echo(
            "Form compilation disabled: set tool.qgsmith.forms.compile = true"
        )
    for path in paths:
        typer.echo(path)


Archive = Annotated[
    Path | None,
    typer.Argument(help="Plugin ZIP. Omit to build from the current project."),
]


@app.command("check")
def check_plugin(
    archive: Archive = None,
    qgis: bool = typer.Option(
        False,
        "--qgis",
        help="Check the QGIS policy, public links and Git sources.",
    ),
    offline: bool = typer.Option(
        False, "--offline", help="Skip public checks with --qgis."
    ),
) -> None:
    """Check ZIP layout, metadata, Python syntax, Bandit and secrets."""
    project = ProjectLocator().discover()
    artifact = check(project, archive)
    for warning in artifact.advisories:
        typer.echo(f"Advisory: {warning}", err=True)
    if qgis:
        review_qgis(project, artifact, typer.echo, online=not offline)
        for key, question in CHECKLIST.items():
            typer.echo(f"[ ] {key}: {question}")
    typer.echo(f"Checked {artifact.path} (SHA-256: {artifact.digest})")


@app.command("publish")
def publish_plugin(
    ctx: typer.Context,
    archive: Archive = None,
    target: Annotated[
        list[str] | None,
        typer.Option(
            "--target", "-t", help="Named destination. Repeat to combine."
        ),
    ] = None,
    all_targets: bool = typer.Option(
        False, "--all", help="Select every configured destination."
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Check the ZIP and show the plan offline."
    ),
    replace: bool = typer.Option(
        False,
        "--replace",
        help="Replace a conflicting same-name ZIP on GitHub, GitLab or Repka.",
    ),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Confirm publication."
    ),
) -> None:
    """Publish one checked ZIP to selected repositories."""
    if bool(target) == all_targets:
        typer.echo(ctx.get_help(), err=True)
        raise typer.BadParameter("Specify --target or --all")
    project = ProjectLocator().discover()
    with snapshot(project, archive) as artifact:
        targets = plan(project, artifact, target or [], all_targets)
        if replace:
            if all(item.provider == "qgis" for item in targets):
                raise typer.BadParameter("QGIS replacement is unsupported")
            typer.echo("Replace conflicting ZIPs outside QGIS; keep Git tags.")
        typer.echo(f"{artifact.path.name} SHA-256: {artifact.digest}")
        for warning in artifact.advisories:
            typer.echo(f"Advisory: {warning}", err=True)
        for item in targets:
            typer.echo(item.describe())
        if dry_run:
            if any(item.provider == "qgis" for item in targets):
                review_qgis(project, artifact, typer.echo, online=False)
                for key, question in CHECKLIST.items():
                    typer.echo(f"[ ] {key}: {question}")
            return
        if not yes:
            typer.confirm("Publish this ZIP?", abort=True)

        def prepare(destination, checked):
            if destination.provider == "qgis":
                return prepare_submission(
                    project,
                    checked,
                    typer.echo,
                    lambda key, text: typer.confirm(
                        f"{key}: {text}", default=False
                    ),
                )
            return prepare_target(destination, checked, replace=replace)

        publish(targets, artifact, prepare, typer.echo)


@app.command("create")
def create_project(
    path: Annotated[Path, typer.Argument(help="Directory to create.")] = Path(
        "."
    ),
    name: str | None = typer.Option(None, "--name"),
    qgis_min: str = typer.Option("3.40", "--qgis-min-version"),
    qgis_max: str = typer.Option("4.99", "--qgis-max-version"),
    with_tests: bool = typer.Option(False, "--with-tests"),
    force: bool = typer.Option(False, "--force"),
    layout: str = typer.Option(
        "root",
        "--layout",
        help="Source layout: 'src' (src/<package>) or 'root' (<package>).",
    ),
    qgis: str | None = typer.Option(
        None,
        "--qgis",
        help="QGIS distribution to configure (vanilla, nextgis, ...).",
    ),
    profile: str | None = typer.Option(None, "--profile"),
    no_init: bool = typer.Option(
        False, "--no-init", help="Skip the init step after scaffolding."
    ),
    no_venv: bool = typer.Option(False, "--no-venv"),
    no_vscode: bool = typer.Option(False, "--no-vscode"),
    verbose: bool = typer.Option(
        False, "--verbose", "-v", help="Print configuration details."
    ),
) -> None:
    """Create a QGIS plugin project and prepare it for development."""
    project_name = (name or path.resolve().name).strip()
    root = ProjectInitializer().initialize(
        path,
        CreateOptions(
            name=project_name,
            qgis_min_version=qgis_min,
            qgis_max_version=qgis_max,
            with_tests=with_tests,
            force=force,
            layout=layout,
            progress=typer.echo if verbose else None,
        ),
    )
    typer.echo(f"Created QGIS plugin project: {root}")
    if no_init:
        typer.echo("Run `qgsmith init` to prepare the project.")
        return
    project = ProjectLocator().discover(root)
    try:
        configuration = ProjectConfigurator(project).initialize(
            InitOptions(
                distribution=qgis,
                profile=profile,
                no_venv=no_venv,
                no_vscode=no_vscode,
            ),
            progress=typer.echo if verbose else None,
        )
    except InitError as error:
        typer.echo(f"Scaffold created, but init failed: {error}", err=True)
        typer.echo("Run `qgsmith init` later to finish preparation.")
        return
    typer.echo(f"Configured QGIS target: {configuration.active}")
    typer.echo("Next: run `qgsmith install` to load the plugin in QGIS.")


@app.command("init")
def initialize_project(
    qgis: str | None = typer.Option(
        None, "--qgis", help="QGIS distribution to configure."
    ),
    profile: str | None = typer.Option(None, "--profile"),
    no_venv: bool = typer.Option(False, "--no-venv"),
    no_vscode: bool = typer.Option(False, "--no-vscode"),
    verbose: bool = typer.Option(
        False, "--verbose", "-v", help="Print configuration details."
    ),
) -> None:
    """Prepare an existing project: QGIS, profile, venv, VS Code."""
    project = ProjectLocator().discover()
    configurator = ProjectConfigurator(project)
    configuration = configurator.initialize(
        InitOptions(
            distribution=qgis,
            profile=profile,
            no_venv=no_venv,
            no_vscode=no_vscode,
        ),
        progress=typer.echo if verbose else None,
    )
    typer.echo(f"Configured QGIS target: {configuration.active}")
    typer.echo(
        f"Configuration written: {ConfigurationCache(project.root).path}"
    )


@app.command("install")
def install_plugin(
    qgis: str | None = typer.Option(
        None,
        "--qgis",
        help="QGIS distribution (default: active target from configure.json).",
    ),
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Install into this directory."),
    ] = None,
    editable: bool = typer.Option(
        False, "--editable", help="Link files to the source tree."
    ),
    force: bool = typer.Option(
        False, "--force", help="Overwrite an existing installation."
    ),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Do not ask for confirmation."
    ),
) -> None:
    """Install the plugin into the configured QGIS target or an output."""
    project = ProjectLocator().discover()
    distribution = None
    if qgis is not None:
        try:
            distribution = QgisDistribution(qgis)
        except ValueError as error:
            raise ValueError(
                f"Unknown QGIS distribution: {qgis!r}; expected one of: "
                + ", ".join(item.value for item in QgisDistribution)
            ) from error
    path = PluginInstaller(project).install(
        InstallOptions(
            distribution=distribution,
            output=output,
            editable=editable,
            force=force,
            interactive=not yes,
        )
    )
    typer.echo(f"Installed {project.name} to {path}")


@app.command("uninstall")
def uninstall_plugin(
    qgis: str | None = typer.Option(
        None,
        "--qgis",
        help="QGIS distribution (default: active target from configure.json).",
    ),
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Remove from this directory."),
    ] = None,
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Do not ask for confirmation."
    ),
) -> None:
    """Remove an installed plugin from the configured target or output."""
    project = ProjectLocator().discover()
    distribution = None
    if qgis is not None:
        try:
            distribution = QgisDistribution(qgis)
        except ValueError as error:
            raise ValueError(
                f"Unknown QGIS distribution: {qgis!r}; expected one of: "
                + ", ".join(item.value for item in QgisDistribution)
            ) from error
    path = PluginInstaller(project).uninstall(
        InstallOptions(
            distribution=distribution,
            output=output,
            interactive=not yes,
        )
    )
    typer.echo(f"Removed {project.name} from {path}")


@app.command("pack")
def pack_plugin(
    output: Annotated[
        Path | None,
        typer.Option(
            "--output", "-o", help="Output directory (default: dist/)."
        ),
    ] = None,
    keep_build: bool = typer.Option(
        False, "--keep-build", help="Keep the staging directory for debugging."
    ),
) -> None:
    """Build a distributable zip archive of the plugin."""
    project = ProjectLocator().discover()
    archive = PluginPackager(project).pack(
        PackOptions(output=output, keep_build=keep_build)
    )
    typer.echo(str(archive))


@qgis_app.command("detect")
def detect_qgis(
    verbose: bool = typer.Option(
        False, "--verbose", "-v", help="Print discovery details."
    ),
) -> None:
    """Discover validated QGIS runtimes and store them in configure.json."""
    project = ProjectLocator().discover()
    service = QgisDiscoveryService(
        QgisDiscoveryProviderFactory().for_current_platform(), QgisProbe()
    )
    report = service.discover_with_report()
    cache = ConfigurationCache(project.root)
    cache.write_discovered(report.environments)
    if verbose:
        for line in report.lines():
            typer.echo(line)
    if not report.environments:
        typer.echo(f"No usable QGIS runtime found. Updated: {cache.path}")
        if not verbose and report.failures:
            typer.echo(
                f"Run `qgsmith qgis detect -v` to see {len(report.failures)} "
                "failure(s)."
            )
        return
    typer.echo(
        f"Found {len(report.environments)} validated QGIS environment(s):"
    )
    for index, environment in enumerate(report.environments, start=1):
        typer.echo(
            f"{index}. QGIS {environment.version} "
            f"({environment.environment_type.value}, {environment.source})"
        )
        typer.echo(f"   QGIS:   {environment.command.executable}")
        typer.echo(f"   Python: {environment.python_command.executable}")
        typer.echo(f"   Prefix: {environment.prefix}")
        typer.echo(f"   Plugins: {environment.standard_plugins_path}")
        if environment.process_command is not None:
            typer.echo(f"   Process: {environment.process_command.executable}")
    typer.echo(f"Cache written: {cache.path}")


@config_app.command("pre-commit")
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


@config_app.command("vscode")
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


def main() -> None:
    """Run the qgsmith command-line application."""
    try:
        app()
    except (OSError, RuntimeError, ValueError) as error:
        typer.echo(f"Error: {error}", err=True)
        raise SystemExit(1) from None
