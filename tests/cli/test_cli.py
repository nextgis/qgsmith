# SPDX-License-Identifier: GPL-2.0-or-later

import json
import shlex
from importlib.metadata import version
from pathlib import Path
from zipfile import ZipFile

import pytest
import tomlkit
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.features.profile.probe import QgisProfile, QgisProfiles
from qgsmith.features.project.configuration import (
    Configuration,
    ConfigurationCache,
    QgisTarget,
)
from qgsmith.features.qgis.models import (
    QgisCandidate,
    QgisCommand,
    QgisEnvironment,
)
from qgsmith.features.qgis.service import DiscoveryReport

runner = CliRunner()


def _bash_completion(*words: str) -> list[str]:
    result = runner.invoke(
        app,
        [],
        env={
            "_QGSMITH_COMPLETE": "complete_bash",
            "COMP_WORDS": " ".join(("qgsmith", *words)),
            "COMP_CWORD": str(len(words)),
            "_TYPER_COMPLETE_TEST_DISABLE_SHELL_DETECTION": None,
        },
    )
    assert result.exit_code == 0, (words, result.output, result.exception)
    assert not result.stderr, (words, result.stderr)
    return result.stdout.strip().splitlines()


@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
def test_log_file_cannot_modify_archive_input(tmp_path, monkeypatch, alias):
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["project", "create", "maps"]).exit_code == 0
    archive = tmp_path / "plugin.zip"
    archive.write_bytes(b"not a ZIP; must remain intact")
    log = archive if alias == "direct" else tmp_path / "events.log"
    if alias == "symlink":
        log.symlink_to(archive)
    elif alias == "hardlink":
        log.hardlink_to(archive)
    args = [
        "--project",
        "maps",
        "package",
        "check",
        str(archive),
        "--log-file",
        str(log),
    ]
    result = runner.invoke(app, args)
    assert result.exit_code == 2 and "--log-file" in result.stderr
    assert archive.read_bytes() == b"not a ZIP; must remain intact"


def test_log_cannot_create_missing_form_input(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(
        app,
        [
            "--project",
            "missing-project",
            "forms",
            "preview",
            "missing.ui",
            "--log-file",
            "missing.ui",
        ],
    )
    assert result.exit_code == 2, result.output
    assert "overlaps a command input or output" in result.stderr
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("entry", ["pyproject.toml", "editable", "new-source"])
def test_log_file_cannot_modify_project_inputs(tmp_path, monkeypatch, entry):
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["project", "create", "maps"]).exit_code == 0
    source = Path("maps/__init__.py")
    if entry == "editable":
        assert (
            runner.invoke(
                app,
                [
                    "--project",
                    "maps",
                    "plugin",
                    "install",
                    "-e",
                    "-o",
                    "sandbox",
                ],
            ).exit_code
            == 0
        )
        log = Path("sandbox/maps/__init__.py")
    else:
        log = Path("maps") / ("events.py" if entry == "new-source" else entry)
    before = log.read_bytes() if log.exists() else None
    result = runner.invoke(
        app, ["--project", "maps", "project", "build", "--log-file", str(log)]
    )
    assert result.exit_code == 2 and "--log-file" in result.stderr
    assert (log.read_bytes() if log.exists() else None) == before
    assert source.is_file()


def test_safe_log_can_be_appended_on_repeat(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    args = ["qgis", "list", "--quiet", "--log-file", "events.log"]
    assert runner.invoke(app, args).exit_code == 0
    log = Path("events.log")
    before = log.read_bytes()
    assert runner.invoke(app, args).exit_code == 0
    header, _, events = before.partition(b"\n")
    assert header and events and log.read_bytes() == before + events


def test_log_cannot_become_a_missing_configured_input(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["project", "create", "maps"]).exit_code == 0
    config = Path("maps/pyproject.toml")
    document = tomlkit.parse(config.read_text(encoding="utf-8"))
    build = document["tool"]["qgsmith"]["build"]
    files = [{"source": "asset.log", "target": "asset.txt"}]
    assert build["source"] == "."
    build["files"] = files
    config.write_text(tomlkit.dumps(document), encoding="utf-8")
    parsed = tomlkit.parse(config.read_text(encoding="utf-8"))
    assert parsed["tool"]["qgsmith"]["build"] == {
        "source": ".",
        "files": files,
    }
    result = runner.invoke(
        app,
        [
            "--project",
            "maps",
            "project",
            "build",
            "--log-file",
            "maps/asset.log",
        ],
    )
    assert result.exit_code == 2, result.output
    assert "overlaps a configured project input or output" in result.stderr
    assert not Path("maps/asset.log").exists()


@pytest.mark.parametrize("entry", ["asset.log", "assets"])
def test_log_cannot_become_a_missing_qrc_input(tmp_path, monkeypatch, entry):
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["project", "create", "maps"]).exit_code == 0
    with Path("maps/pyproject.toml").open("a", encoding="utf-8") as config:
        config.write('\n[tool.qgsmith.resources]\nfiles=["assets.qrc"]\n')
    (tmp_path / "maps/assets").mkdir()
    Path("maps/assets.qrc").write_text(
        f"<RCC><qresource><file>{entry}</file></qresource></RCC>",
        encoding="utf-8",
    )
    log = Path("maps") / (
        entry if entry == "asset.log" else "assets/asset.log"
    )
    assert not log.exists()
    result = runner.invoke(
        app, ["--project", "maps", "project", "build", "--log-file", str(log)]
    )
    assert not log.exists(), result.output
    assert result.exit_code == 2 and "--log-file" in result.stderr
    assert "is a Qt resource input" in result.stderr
    assert not Path("maps/build").exists()


def test_create_rejects_unusable_name_before_writing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["project", "create", "My Maps"])
    assert (
        result.exit_code == 2
        and "Invalid plugin package name" in result.stderr
    )
    assert not list(tmp_path.iterdir())


def test_setup_asks_only_in_tty_for_same_version_installations(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["project", "create", "maps"]).exit_code == 0
    environments = tuple(
        QgisEnvironment(
            QgisCommand(path / "qgis"),
            path,
            path / "plugins",
            "3.44",
            QgisCommand(path / "python"),
            "3.12",
            "6",
            "test",
        )
        for path in (tmp_path / "First QGIS", tmp_path / "Second QGIS")
    )
    directory = tmp_path / "profiles/default"
    directory.mkdir(parents=True)
    profile = QgisProfile("default", directory, directory / "python/plugins")
    monkeypatch.setattr(
        "qgsmith.features.project.setup.QgisDiscoveryService.discover_with_report",
        lambda self: DiscoveryReport((), environments),
    )
    monkeypatch.setattr(
        "qgsmith.features.project.setup.QgisProfileProbe.probe",
        lambda self, env: QgisProfiles(directory.parent, (profile,)),
    )
    args = [
        "--project",
        "maps",
        "project",
        "setup",
        "--no-vscode",
        "--profile",
        "default",
    ]
    failed = runner.invoke(app, args)
    assert failed.exit_code == 1 and "--qgis" in failed.stderr
    config = ConfigurationCache(tmp_path / "maps")
    assert not config.path.exists()
    monkeypatch.setattr(
        "qgsmith.cli.runtime.Output.can_prompt",
        lambda self, no_input: not no_input,
    )
    run = runner.invoke(app, args, input="2\n")
    assert run.exit_code == 0, run.output
    for env in environments:
        assert str(env.command.executable) in run.stderr
    assert config.read().active_target.command == environments[1].command


def test_merge_usage_has_one_pair_of_brackets():
    result = runner.invoke(app, ["i18n", "merge", "-h"])
    assert result.exit_code == 0
    assert "TARGET [SOURCE...] [OPTIONS]" in result.stdout
    assert "[[SOURCE...]]" not in result.stdout


@pytest.mark.parametrize("width", [40, 80, 120])
def test_help_on_all_registered_levels_at_supported_widths(width):
    result = runner.invoke(
        app, ["package", "info", "--help"], terminal_width=width
    )
    assert result.exit_code == 0, (result.output, result.exception)
    assert "ARCHIVE" in result.stdout and "--log-file" in result.stdout


def test_long_help_groups_flags_by_task():
    result = runner.invoke(app, ["i18n", "update", "-h"], terminal_width=40)
    assert result.exit_code == 0
    blocks = result.stdout.split("\n\n")
    for heading, flag in (
        ("Action", "--no-obsolete"),
        ("Selection", "-d, --domain"),
        ("Confirmation", "--confirm-removal"),
        ("Output", "--json"),
        ("Logging", "--log-file"),
        ("Help", "-h, --help"),
    ):
        assert any(
            block.startswith(heading) and flag in block for block in blocks
        )


@pytest.mark.parametrize("width", [40, 80, 120])
def test_qgis_table_keeps_unicode_paths_and_unknown_versions(
    tmp_path, monkeypatch, width
):
    from rich.cells import cell_len

    monkeypatch.setenv("COLUMNS", str(width))
    path = Path("/opt") / ("地図" * 16 + " shared") / "qgis"
    candidates = (
        QgisCandidate(QgisCommand(path), "Synthetic"),
        QgisCandidate(QgisCommand(Path("/opt/別/qgis")), "Synthetic"),
    )
    monkeypatch.setattr(
        "qgsmith.features.qgis.service.QgisDiscoveryService.installations",
        lambda self: candidates,
    )
    result = runner.invoke(app, ["qgis", "list", "--color", "never"])
    assert result.exit_code == 0, result.output
    assert all(cell_len(line) <= width for line in result.stdout.splitlines())
    assert result.stdout.count("Unknown") == 2
    assert "".join(str(path).split()) in "".join(result.stdout.split())
    assert ("Path:" in result.stdout) == (width < 120)
    assert "\x1b" not in result.output


@pytest.mark.parametrize(
    "json_mode,no_input,ci,stdin,stderr,allowed",
    [
        (False, False, False, True, True, True),
        (False, True, False, True, True, False),
        (True, False, False, True, True, False),
        (False, False, True, True, True, False),
        (False, False, False, False, True, False),
        (False, False, False, True, False, False),
    ],
)
def test_prompt_policy(
    json_mode, no_input, ci, stdin, stderr, allowed, monkeypatch
):
    from types import SimpleNamespace

    from qgsmith.cli import runtime

    def stream(tty):
        return SimpleNamespace(isatty=lambda: tty)

    monkeypatch.setattr(
        runtime,
        "sys",
        SimpleNamespace(
            stdin=stream(stdin), stderr=stream(stderr), stdout=stream(False)
        ),
    )
    if ci:
        monkeypatch.setenv("CI", "true")
    else:
        monkeypatch.delenv("CI", raising=False)
    assert runtime.Output(json_mode=json_mode).can_prompt(no_input) is allowed


def test_forms_and_plugin_have_structured_results_and_logs(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["project", "create", "maps"]).exit_code == 0
    prefix = ["--project", "maps"]
    flags = [
        "--json",
        "--quiet",
        "--color",
        "always",
        "--log-file",
        "command.log",
    ]
    result = runner.invoke(app, [*prefix, "forms", "compile", *flags])
    assert result.exit_code == 0 and not result.stderr
    assert json.loads(result.stdout)["data"]["paths"] == []
    result = runner.invoke(
        app, [*prefix, "plugin", "install", "-o", "sandbox", *flags]
    )
    assert result.exit_code == 0 and not result.stderr
    assert Path(json.loads(result.stdout)["data"]["path"]).is_dir()
    assert "Compiling forms" in Path("command.log").read_text()
    assert "Building and installing plugin" in Path("command.log").read_text()


@pytest.mark.parametrize("unexpected", [False, True])
def test_gitignore_network_failure_has_safe_diagnostics(
    tmp_path, monkeypatch, unexpected
):
    from urllib.error import URLError

    from qgsmith.features.tools import gitignore

    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["project", "create", "maps"]).exit_code == 0
    before = Path("maps/.gitignore").read_bytes()
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    secret = "arbitrary-upstream-secret"

    def fail(*args, **kwargs):
        if unexpected:
            raise RuntimeError(secret)
        raise URLError(secret)

    monkeypatch.setattr(gitignore, "urlopen", fail)
    result = runner.invoke(
        app,
        [
            "--project",
            "maps",
            "tools",
            "setup",
            "gitignore",
            "--log-file",
            "tools.log",
        ],
    )
    assert result.exit_code == 1 and secret not in result.output
    log = Path("tools.log").read_text()
    assert secret not in log
    assert bool(list(tmp_path.glob("qgsmith-*.log"))) == unexpected
    if unexpected:
        assert "Unexpected failure" in result.stderr
    else:
        assert "Could not download Python.gitignore" in result.stderr
        assert "check network access" in log
    assert Path("maps/.gitignore").read_bytes() == before


def test_tools_setup_only_applies_selected_tools_and_explicit_hooks(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["project", "create", "maps"]).exit_code == 0
    monkeypatch.setattr(
        "qgsmith.features.tools.gitignore.urlopen",
        lambda *a, **k: pytest.fail("network access"),
    )
    monkeypatch.setattr(
        "qgsmith.cli.commands.tools.PreCommitHookInstaller.install",
        lambda self: pytest.fail("implicit hook installation"),
    )
    root = Path("maps")
    ignore = root / ".gitignore"
    ignore.write_bytes(b"user-owned\n")
    config = root / "pyproject.toml"
    before = config.read_bytes()
    command = ["--project", "maps", "tools", "setup"]
    result = runner.invoke(app, [*command, "pre-commit", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["data"]["hooksInstalled"] is False
    assert (
        config.read_bytes() == before
        and ignore.read_bytes() == b"user-owned\n"
    )
    hooks_config = root / ".pre-commit-config.yaml"
    before = hooks_config.read_bytes()
    result = runner.invoke(app, [*command, "ruff"])
    assert result.exit_code == 0, result.output
    assert "[tool.ruff]" in config.read_text()
    assert hooks_config.read_bytes() == before
    assert ignore.read_bytes() == b"user-owned\n"


@pytest.mark.parametrize("failed", ["gitignore", "hooks"])
def test_tools_setup_reports_partial_results(tmp_path, monkeypatch, failed):
    from urllib.error import URLError

    from qgsmith.features.tools.pre_commit import PreCommitInstallationError

    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["project", "create", "maps"]).exit_code == 0

    def network_error(*args, **kwargs):
        raise URLError("private transport detail")

    def hook_error(self):
        raise PreCommitInstallationError("hooks unavailable")

    monkeypatch.setattr(
        "qgsmith.features.tools.gitignore.urlopen", network_error
    )
    monkeypatch.setattr(
        "qgsmith.cli.commands.tools.PreCommitHookInstaller.install", hook_error
    )
    remaining = (
        ["gitignore", "pre-commit"]
        if failed == "gitignore"
        else ["pre-commit", "--install"]
    )
    run = runner.invoke(
        app,
        ["--project", "maps", "tools", "setup", "--json", "ruff", *remaining],
    )
    assert run.exit_code == 3, run.output
    result = json.loads(run.stdout)["data"]
    assert list(result["completed"]) == (
        ["ruff"] if failed == "gitignore" else ["ruff", "pre-commit"]
    )
    assert result["hooksInstalled"] is False
    assert "Continue with:" in result["recovery"]
    assert "[tool.ruff]" in Path("maps/pyproject.toml").read_text()
    assert Path("maps/.pre-commit-config.yaml").exists() == (failed == "hooks")


@pytest.mark.parametrize("phase", ["profile", "editor"])
def test_project_setup_reports_partial_results(tmp_path, monkeypatch, phase):
    monkeypatch.chdir(tmp_path)
    launcher = QgisCommand(tmp_path / "qgis")
    environment = QgisEnvironment(
        launcher,
        tmp_path,
        tmp_path / "plugins",
        "3.44",
        QgisCommand(tmp_path / "python"),
        "3.12",
        "6",
        "test",
    )
    directory = tmp_path / "profiles/default"
    directory.mkdir(parents=True)
    profile = QgisProfile("default", directory, directory / "python/plugins")
    monkeypatch.setattr(
        "qgsmith.features.project.setup.QgisDiscoveryService.discover_with_report",
        lambda self: DiscoveryReport((), (environment,)),
    )
    monkeypatch.setattr(
        "qgsmith.features.project.setup.QgisProfileProbe.probe",
        lambda self, env: QgisProfiles(directory.parent, (profile,)),
    )

    def blocked(*args):
        raise OSError("editor files are read-only")

    if phase == "profile":
        args = [
            "project",
            "create",
            "maps",
            "--setup",
            "--profile",
            "sandbox",
            "--qgis",
            "./qgis",
        ]
    else:
        assert runner.invoke(app, ["project", "create", "maps"]).exit_code == 0
        monkeypatch.setattr(
            "qgsmith.features.project.setup.VscodeConfigurator.update", blocked
        )
        args = ["--project", "maps", "project", "setup"]
    result = runner.invoke(app, [*args, "--no-input", "--json"])
    assert result.exit_code == 3, result.output
    data = json.loads(result.stdout)["data"]
    assert (
        "project setup" in data["recovery"]
        and str(tmp_path / "maps") in data["recovery"]
    )
    assert Path("maps/pyproject.toml").is_file()
    config = Path("maps/.qgsmith/configure.json")
    assert config.exists() == (phase == "editor")
    if phase == "editor":
        assert data["configuration"] == str(config.resolve())
    else:
        assert "sandbox" in result.stderr and data["path"] == str(
            tmp_path / "maps"
        )
        retry = shlex.split(data["recovery"].split("Continue with: ", 1)[1])
        assert retry == [
            "qgsmith",
            "--project",
            str(tmp_path / "maps"),
            "project",
            "setup",
            "--qgis",
            str(tmp_path / "qgis"),
            "--profile",
            "sandbox",
            "--no-input",
        ]
    readme = Path("maps/README.md").read_text()
    assert readme.index("project setup") < readme.index("plugin install")


def test_uninstall_yes_refuses_unmanaged_destination(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert (
        runner.invoke(
            app, ["project", "create", "maps", "--no-setup"]
        ).exit_code
        == 0
    )
    target = tmp_path / "sandbox/maps"
    target.mkdir(parents=True)
    (target / "metadata.txt").write_text(
        "[general]\nname=maps\nversion=0.1.0\n"
    )
    (target / "other.txt").write_bytes(b"foreign file")
    result = runner.invoke(
        app,
        ["--project", "maps", "plugin", "uninstall", "-o", "sandbox", "-y"],
    )
    assert result.exit_code == 1 and "Unmanaged installation" in result.stderr
    assert (target / "other.txt").read_bytes() == b"foreign file"


def test_setup_refreshes_discovery_instead_of_trusting_saved_environment(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    assert (
        runner.invoke(
            app, ["project", "create", "maps", "--no-setup"]
        ).exit_code
        == 0
    )

    def environment(name, version):
        path = tmp_path / name
        return QgisEnvironment(
            QgisCommand(path / "qgis"),
            path,
            path / "plugins",
            version,
            QgisCommand(path / "python"),
            "3.12",
            "6",
            "test",
        )

    first, second = environment("A", "3.44"), environment("B", "4.0")
    available = [first]
    probes = []

    def discover(self):
        probes.append(tuple(available))
        return DiscoveryReport((), tuple(available))

    directory = tmp_path / "profiles/default"
    directory.mkdir(parents=True)
    profile = QgisProfile("default", directory, directory / "python/plugins")
    monkeypatch.setattr(
        "qgsmith.features.project.setup.QgisDiscoveryService.discover_with_report",
        discover,
    )
    monkeypatch.setattr(
        "qgsmith.features.project.setup.QgisProfileProbe.probe",
        lambda self, env: QgisProfiles(directory.parent, (profile,)),
    )
    command = [
        "--project",
        "maps",
        "project",
        "setup",
        "--no-input",
        "--no-vscode",
    ]
    assert runner.invoke(app, command).exit_code == 0
    available.append(second)
    assert runner.invoke(app, [*command, "--qgis", "4.0"]).exit_code == 0
    available.remove(first)
    assert runner.invoke(app, [*command, "--qgis", "3.44"]).exit_code != 0
    assert probes == [(first,), (first, second), (second,)]
    config = json.loads(
        (tmp_path / "maps/.qgsmith/configure.json").read_text()
    )
    assert "venv" not in config and "discovered" not in config["qgis"]


def test_setup_uses_saved_non_discovered_installation(tmp_path, monkeypatch):
    from qgsmith.features.qgis.service import QgisDiscoveryService

    monkeypatch.chdir(tmp_path)
    project = tmp_path / "maps"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nname = "maps"\n')
    directory = tmp_path / "profiles/default"
    directory.mkdir(parents=True)
    command = QgisCommand(tmp_path / "custom-qgis")
    environment = QgisEnvironment(
        command,
        tmp_path,
        tmp_path / "plugins",
        "4.4",
        QgisCommand(tmp_path / "python"),
        "3",
        "6",
        "test",
    )
    cache = ConfigurationCache(project)
    cache.write(Configuration(installation=command))
    monkeypatch.setattr(
        QgisDiscoveryService,
        "probe_command",
        lambda self, selected: environment,
    )
    monkeypatch.setattr(
        QgisDiscoveryService,
        "discover_with_report",
        lambda self: pytest.fail(
            "Setup substituted discovery for the saved launcher"
        ),
    )
    monkeypatch.setattr(
        "qgsmith.features.project.setup.QgisProfileProbe.probe",
        lambda self, env: QgisProfiles(
            directory.parent,
            (QgisProfile("default", directory, directory / "python/plugins"),),
        ),
    )
    result = runner.invoke(
        app,
        ["--project", "maps", "project", "setup", "--no-vscode", "--no-input"],
    )
    assert result.exit_code == 0, result.output
    assert cache.read().installation == command
    assert cache.read().active_target.profile_dir == directory


def test_qgis_selector_is_shared_by_setup_tools_and_plugin(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    assert (
        runner.invoke(
            app, ["project", "create", "maps", "--no-setup"]
        ).exit_code
        == 0
    )
    launcher = tmp_path / "QGIS install/bin/qgis"
    launcher.parent.mkdir(parents=True)
    launcher.touch()
    alias = tmp_path / "qgis-link"
    try:
        alias.symlink_to(launcher)
    except OSError as error:
        pytest.skip(f"File symlinks unavailable: {error}")
    first = QgisEnvironment(
        QgisCommand(launcher),
        launcher.parent,
        tmp_path / "plugins",
        "3.44",
        QgisCommand(launcher.parent / "python"),
        "3.12",
        "6",
        "test",
    )
    from dataclasses import replace

    second = replace(first, command=QgisCommand(tmp_path / "other/qgis"))
    available = [first]
    directory = tmp_path / "profiles/default"
    directory.mkdir(parents=True)
    profile = QgisProfile("default", directory, directory / "python/plugins")
    monkeypatch.setattr(
        "qgsmith.features.qgis.service.QgisDiscoveryService.discover_with_report",
        lambda self: DiscoveryReport((), tuple(available)),
    )
    monkeypatch.setattr(
        "qgsmith.features.project.setup.QgisProfileProbe.probe",
        lambda self, env: QgisProfiles(directory.parent, (profile,)),
    )
    monkeypatch.setattr(
        "qgsmith.cli.commands.tools.GithubGitignoreSource.fetch",
        lambda self, template: pytest.fail("VS Code downloaded gitignore"),
    )
    setup = ["project", "setup", "--no-input", "--no-vscode"]
    tools = ["tools", "setup", "vscode", "--no-input"]
    install = ["plugin", "install", "--force"]
    prefix = ["--project", "maps"]
    for selector in (str(launcher), "./qgis-link", "3.44", "vanilla"):
        for command in (setup, tools, install):
            run = runner.invoke(app, [*prefix, *command, "--qgis", selector])
            assert run.exit_code == 0, (command, selector, run.output)
    available.append(second)
    for selector in ("3.44", "vanilla"):
        for command in (setup, tools, install):
            run = runner.invoke(app, [*prefix, *command, "--qgis", selector])
            assert run.exit_code == 1 and "Ambiguous QGIS" in run.stderr
    available.remove(first)
    monkeypatch.setattr(
        "qgsmith.features.qgis.service.QgisDiscoveryService.probe_command",
        lambda self, command: first,
    )
    for command in (setup, tools, install):
        run = runner.invoke(app, [*prefix, *command, "--qgis", "./qgis-link"])
        if command == tools:
            assert run.exit_code == 1
            assert "No QGIS runtime matches" in run.stderr
        else:
            assert run.exit_code == 0, run.output


def test_uninstall_yes_requires_active_when_multiple_targets_exist(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    assert (
        runner.invoke(
            app, ["project", "create", "maps", "--no-setup"]
        ).exit_code
        == 0
    )
    prefix = ["--project", "maps", "plugin"]
    targets = {}
    for distribution in ("vanilla", "nextgis"):
        path = tmp_path / distribution
        targets[distribution] = QgisTarget(
            distribution,
            QgisCommand(path / "qgis"),
            "default",
            path,
            path / "default",
            path / "plugins",
        )
        run = runner.invoke(
            app, [*prefix, "install", "-o", str(path / "plugins")]
        )
        assert run.exit_code == 0, run.output
    ConfigurationCache(tmp_path / "maps").write(Configuration(targets=targets))
    run = runner.invoke(app, [*prefix, "uninstall", "-y"])
    assert run.exit_code == 1 and "Multiple configured targets" in run.stderr
    assert all(
        (target.plugins_dir / "maps/metadata.txt").is_file()
        for target in targets.values()
    )


def test_vscode_cli_owns_interactive_selection(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert (
        runner.invoke(
            app, ["project", "create", "maps", "--no-setup"]
        ).exit_code
        == 0
    )
    environments = []
    for version_id in ("3.44", "4.0"):
        prefix = tmp_path / version_id
        environments.append(
            QgisEnvironment(
                QgisCommand(prefix / "qgis"),
                prefix,
                prefix / "plugins",
                version_id,
                QgisCommand(prefix / "python"),
                "3.12",
                "6",
                "test",
            )
        )
    monkeypatch.setattr(
        "qgsmith.features.qgis.service.QgisDiscoveryService.discover_with_report",
        lambda self: DiscoveryReport((), tuple(environments)),
    )
    monkeypatch.setattr(
        "qgsmith.cli.commands.tools.GithubGitignoreSource.fetch",
        lambda self, template: "*.cache",
    )
    monkeypatch.setattr(
        "qgsmith.cli.runtime.Output.can_prompt",
        lambda self, no_input: not no_input,
    )
    asked = []

    def prompt(*args, **kwargs):
        asked.append(kwargs)
        return 2

    monkeypatch.setattr("qgsmith.cli.commands.tools.typer.prompt", prompt)
    ignore = tmp_path / "maps/.gitignore"
    before = ignore.read_bytes()
    command = ["--project", "maps", "tools", "setup", "vscode"]
    result = runner.invoke(app, [*command, "--no-input"])
    assert result.exit_code == 1 and "--qgis" in result.stderr
    assert not asked and not (tmp_path / "maps/.vscode").exists()
    result = runner.invoke(app, command)
    assert result.exit_code == 0, (result.stderr, result.exception)
    assert len(asked) == 1 and asked[0]["err"] is True
    assert "4.0" in result.stderr and "3.44" in result.stderr
    assert ignore.read_bytes() == before
    settings = json.loads(
        (tmp_path / "maps/.vscode/settings.json").read_text()
    )
    assert settings["python.defaultInterpreterPath"] == str(
        tmp_path / "4.0/python"
    )


def test_uninstall_cli_decline_retains_files_and_no_input_does_not_read(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    assert (
        runner.invoke(
            app, ["project", "create", "maps", "--no-setup"]
        ).exit_code
        == 0
    )
    prefix = ["--project", "maps", "plugin"]
    result = runner.invoke(app, [*prefix, "install", "-o", "sandbox"])
    assert result.exit_code == 0, result.output
    path = tmp_path / "sandbox/maps/metadata.txt"
    original = path.read_bytes()
    command = [*prefix, "uninstall", "-o", "sandbox"]

    def decline(prompt, *, default, err):
        assert str(path.parent) in prompt and not default and err
        return False

    monkeypatch.setattr(
        "qgsmith.cli.runtime.Output.can_prompt",
        lambda self, no_input: not no_input,
    )
    monkeypatch.setattr("qgsmith.cli.commands.plugin.typer.confirm", decline)
    result = runner.invoke(app, command)
    assert result.exit_code == 1 and "cancelled" in result.stderr
    assert path.read_bytes() == original

    def must_not_prompt(*args, **kwargs):
        pytest.fail("Non-interactive uninstall tried to prompt")

    monkeypatch.setattr(
        "qgsmith.cli.commands.plugin.typer.confirm", must_not_prompt
    )
    result = runner.invoke(app, [*command, "--no-input"])
    assert result.exit_code == 2 and "--yes" in result.stderr
    assert path.read_bytes() == original
    result = runner.invoke(app, [*command, "--no-input", "--yes"])
    assert result.exit_code == 0 and not path.exists()


@pytest.mark.parametrize(
    "group,commands",
    [
        ("project", "create migrate setup info check build watch clean"),
        ("plugin", "install uninstall enable disable load unload reload info"),
        ("package", "build info check publish"),
        ("tools", "list setup check"),
        ("qgis", "list info use run ps stop restart python shell"),
        ("profile", "list create info use remove"),
        ("forms", "list check compile preview"),
        ("resources", "list check compile"),
        (
            "i18n",
            "setup add list remove update check stats "
            "compile convert merge extract",
        ),
    ],
)
def test_help_and_completion_for_every_command(
    group, commands, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    assert set(_bash_completion(group, "")) == set(commands.split())
    for args in (
        [],
        ["-h"],
        [group],
        [group, "-h"],
        *([group, command, "-h"] for command in commands.split()),
    ):
        result = runner.invoke(app, args, terminal_width=80)
        assert result.exit_code == 0, (args, result.output, result.exception)
        assert "Usage: qgsmith" in result.stdout
        assert "╭" not in result.stdout
        if len(args) == 3:
            assert "Examples:" in result.stdout
    assert not list(tmp_path.iterdir())


def test_root_completion_keeps_grouped_help():
    help_result = runner.invoke(app, ["-h"])
    assert help_result.exit_code == 0, help_result.output
    for heading in ("Development:", "QGIS:", "Components:", "Options:"):
        assert heading in help_result.stdout
    for option in ("--show-completion", "--install-completion"):
        assert option in help_result.stdout

    assert set(_bash_completion("")) == {
        "project",
        "plugin",
        "package",
        "tools",
        "qgis",
        "profile",
        "forms",
        "resources",
        "i18n",
    }
    assert set(_bash_completion("--")) == {
        "--project",
        "--version",
        "--help",
        "--show-completion",
        "--install-completion",
    }


@pytest.mark.parametrize("shell", ["bash", "zsh", "fish"])
def test_show_completion_generates_a_script_for_qgsmith(shell, monkeypatch):
    monkeypatch.setenv("_TYPER_COMPLETE_TEST_DISABLE_SHELL_DETECTION", "1")
    result = runner.invoke(app, ["--show-completion", shell])
    assert result.exit_code == 0, (result.output, result.exception)
    assert not result.stderr
    assert f"_QGSMITH_COMPLETE=complete_{shell}" in result.stdout


@pytest.mark.parametrize(
    "words,expected",
    [
        (
            ("--project", "'missing project'", "project", "c"),
            {"create", "check", "clean"},
        ),
        (("plugin", "install", "-"), {"-e", "-o", "-h", "--no-now"}),
        (("qgis", "run", "--no-s"), {"--no-splash"}),
        (("qgis", "python", "--color", "a"), {"always", "auto"}),
        (("project", "create", "demo", "--no-set"), {"--no-setup"}),
    ],
)
def test_completion_resolves_options_and_values(words, expected):
    assert expected <= set(_bash_completion(*words))


@pytest.mark.parametrize("words", [("--col",), ("--color", "a")])
def test_completion_leaves_passthrough_options_to_the_child(words):
    assert _bash_completion("qgis", "python", "--", *words) == []


@pytest.mark.parametrize(
    "option",
    ["--version", "-V", "--help", "--show-completion", "--install-completion"],
)
def test_completion_does_not_run_root_option_callbacks(
    tmp_path, monkeypatch, option
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    assert _bash_completion(option, "qg") == ["qgis"]
    assert not list(tmp_path.iterdir())


def test_version_and_removed_names():
    assert (
        runner.invoke(app, ["-V"]).stdout.strip()
        == f"qgsmith {version('qgsmith')}"
    )
    for args in (
        ["pack"],
        ["install"],
        ["create"],
        ["init"],
        ["check"],
        ["publish"],
        ["config"],
        ["qgis", "detect"],
    ):
        assert runner.invoke(app, args).exit_code == 2


def test_missing_archive_prints_leaf_help_to_stderr():
    result = runner.invoke(app, ["package", "info"])
    assert result.exit_code == 2
    assert "Missing argument 'ARCHIVE'" in result.stderr
    assert "qgsmith package info ARCHIVE" in result.stderr
    assert "Examples:" in result.stderr
    assert not result.stdout


@pytest.mark.parametrize(
    "args, error, usage",
    [
        (["protected-marker"], "No such command", "qgsmith [--project PATH]"),
        (["--protected-marker"], "No such option", "qgsmith [--project PATH]"),
        (["--project"], "requires an argument", "qgsmith [--project PATH]"),
        (["qgis", "protected-marker"], "No such command", "qgsmith qgis"),
        (["qgis", "--protected-marker"], "No such option", "qgsmith qgis"),
        (
            ["package", "info", "--log-file"],
            "requires an argument",
            "qgsmith package info ARCHIVE",
        ),
    ],
)
def test_usage_errors_show_context_help_and_are_sanitized(
    args, error, usage, monkeypatch
):
    monkeypatch.setenv("QGSMITH_TEST_CREDENTIAL", "protected-marker")
    result = runner.invoke(app, args)
    assert result.exit_code == 2, result.output
    assert not result.stdout
    first_line = result.stderr.splitlines()[0]
    assert first_line.startswith("error: ") and error in first_line
    assert "protected-marker" not in result.stderr
    assert f"Usage: {usage}" in result.stderr


def test_explicit_project_and_caller_relative_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("maps", "other"):
        created = runner.invoke(
            app,
            [
                "project",
                "create",
                name,
                "--layout",
                "src",
                "--with-tests",
                "--no-setup",
            ],
        )
        assert created.exit_code == 0, created.output
    assert (tmp_path / "maps/src/maps/__init__.py").is_file()
    assert (tmp_path / "maps/tests/test_plugin.py").is_file()
    other = tmp_path / "other"
    monkeypatch.chdir(other)
    prefix = ["--project", "../maps"]
    directory = runner.invoke(app, [*prefix, "project", "build", "--json"])
    assert directory.exit_code == 0, directory.output
    assert json.loads(directory.stdout) == {
        "schemaVersion": 1,
        "data": {
            "path": str(tmp_path / "maps/build/maps"),
            "package": "maps",
            "fileCount": 5,
        },
        "warnings": [],
    }
    result = runner.invoke(
        app, [*prefix, "package", "build", "-o", "artifacts", "--json"]
    )
    assert result.exit_code == 0, result.output
    assert Path.cwd() == other
    assert not result.stderr
    payload = json.loads(result.stdout)
    archive = other / "artifacts/maps-0.1.0.zip"
    assert payload["data"]["path"] == str(archive)
    with ZipFile(archive) as plugin:
        assert "maps/metadata.txt" in plugin.namelist()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.chdir(outside)
    inspected = runner.invoke(
        app,
        [
            "package",
            "info",
            "../other/artifacts/maps-0.1.0.zip",
            "--files",
            "--json",
        ],
    )
    assert inspected.exit_code == 0, inspected.output
    info = json.loads(inspected.stdout)
    assert info["data"]["sha256"] == payload["data"]["sha256"]
    assert "maps/metadata.txt" in info["data"]["files"]
    assert (tmp_path / "maps/build/maps/metadata.txt").is_file()
    assert not (other / "build").exists()
    default = runner.invoke(app, [*prefix, "package", "build", "-q"])
    assert default.exit_code == 0, default.output
    assert (tmp_path / "maps/dist/maps-0.1.0.zip").exists()
    assert not default.stderr


def test_explicit_invalid_project_cannot_fall_back_to_parent(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    assert (
        runner.invoke(
            app, ["project", "create", "maps", "--no-setup"]
        ).exit_code
        == 0
    )
    monkeypatch.chdir(tmp_path / "maps")
    Path("sub").mkdir()
    for path in ("missing", "sub", "pyproject.toml"):
        result = runner.invoke(app, ["--project", path, "project", "build"])
        assert result.exit_code == 2
        assert "--project" in result.stderr
    assert not Path("build").exists()


def test_list_discovers_each_time_without_running_qgis(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    candidates = []

    class Provider:
        def discover(self):
            return candidates

    monkeypatch.setattr(
        "qgsmith.features.qgis.service.QgisDiscoveryProviderFactory.for_current_platform",
        lambda self: [Provider()],
    )
    for names in (("first",), ("first", "second"), ("second",)):
        paths = [tmp_path / name / "qgis" for name in names]
        candidates[:] = [
            QgisCandidate(QgisCommand(path), "test") for path in paths
        ]
        result = runner.invoke(
            app, ["qgis", "list", "--json", "--color", "always"]
        )
        assert result.exit_code == 0, result.output
        assert not result.stderr
        assert json.loads(result.stdout) == {
            "schemaVersion": 1,
            "data": [
                {
                    "executable": str(path),
                    "command": [str(path)],
                    "selector": str(path),
                    "type": "native",
                    "source": "test",
                    "version": None,
                }
                for path in paths
            ],
            "warnings": [],
        }
    assert not list(tmp_path.iterdir())


def test_list_versions_without_probing(tmp_path, monkeypatch):
    launcher = tmp_path / "bin/qgis"
    launcher.parent.mkdir()
    launcher.touch()
    native = tmp_path / "lib"
    native.mkdir()
    (native / "libqgis_core.so.4.4.0").touch()
    deployment = tmp_path / "flatpak deployment"
    library = deployment / "files/lib/libqgis_core.so.3.44.16"
    library.parent.mkdir(parents=True)
    library.touch()
    ref = "com.nextgis.ngqgis.ltr/x86_64/stable"
    flatpak = tmp_path / "flatpak"

    class Provider:
        def discover(self):
            yield QgisCandidate(QgisCommand(launcher), "PATH")
            yield QgisCandidate(
                QgisCommand(
                    flatpak,
                    (
                        "run",
                        "--system",
                        "--arch=x86_64",
                        "--branch=stable",
                        "com.nextgis.ngqgis.ltr",
                    ),
                ),
                "Flatpak",
            )

    def location(args, **kwargs):
        from subprocess import CompletedProcess

        if args[0].name in {"pacman", "dpkg-query", "rpm"}:
            assert args[-1] == launcher
            return CompletedProcess(args, 1, b"")
        assert args == [flatpak, "info", "--system", "--show-location", ref]
        return CompletedProcess(args, 0, f"{deployment}\n")

    monkeypatch.setattr(
        "qgsmith.features.qgis.service.QgisDiscoveryProviderFactory.for_current_platform",
        lambda self: [Provider()],
    )
    monkeypatch.setattr(
        "qgsmith.features.qgis.service.subprocess.run", location
    )
    text = runner.invoke(app, ["qgis", "list"])
    assert "4.4.0" in text.stdout and "3.44.16" in text.stdout
    result = runner.invoke(app, ["qgis", "list", "--json"])
    assert {row["version"] for row in json.loads(result.stdout)["data"]} == {
        "4.4.0",
        "3.44.16",
    }
    (native / "libqgis_core.so.3.40.0").touch()
    library.unlink()
    result = runner.invoke(app, ["qgis", "list", "--json"])
    assert [row["version"] for row in json.loads(result.stdout)["data"]] == [
        None,
        None,
    ]


def test_logging_expected_and_unexpected_failures(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr("tempfile.tempdir", None)
    result = runner.invoke(app, ["qgis", "list", "--log-level", "debug"])
    assert result.exit_code == 2
    assert "--log-file" in result.stderr
    result = runner.invoke(app, ["package", "info", "missing.zip", "--json"])
    assert result.exit_code == 1 and not result.stdout
    assert "missing.zip" in result.stderr and not list(tmp_path.iterdir())

    secret = "unique-synthetic-credential"

    def broken(self):
        try:
            raise KeyError(secret)
        except KeyError as error:
            raise RuntimeError(f"Authorization: Bearer {secret}") from error

    monkeypatch.setattr(
        "qgsmith.cli.commands.qgis.QgisDiscoveryService.installations", broken
    )
    result = runner.invoke(
        app, ["qgis", "list", "--json", "--log-file", "events.log"]
    )
    assert result.exit_code == 1 and not result.stdout
    assert (
        "Diagnostic log:" in result.stderr and "Traceback" not in result.stderr
    )
    report = Path(
        result.stderr.split("Diagnostic log: ")[1].strip()
    ).read_text()
    assert all(
        value in report
        for value in ("Discovering QGIS", "RuntimeError", "KeyError", "broken")
    )
    assert (
        secret not in report + result.stderr + Path("events.log").read_text()
    )


def test_setup_uses_existing_default_and_leaves_existing_venv(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    assert (
        runner.invoke(
            app, ["project", "create", "maps", "--no-setup"]
        ).exit_code
        == 0
    )
    installed = tmp_path / "installation"
    run = QgisCommand(installed / "qgis")
    python = QgisCommand(installed / "python")
    environment = QgisEnvironment(
        run,
        installed,
        installed / "plugins",
        "3.44",
        python,
        "3.12",
        "6",
        "test",
    )
    discovery = DiscoveryReport((), (environment,))
    base = tmp_path / "profiles"
    (base / "other").mkdir(parents=True)
    other = QgisProfile("other", base / "other", base / "other/plugins")
    default = QgisProfile(
        "default", base / "default", base / "default/plugins"
    )
    monkeypatch.setattr(
        "qgsmith.features.project.setup.QgisDiscoveryService.discover_with_report",
        lambda self: discovery,
    )
    monkeypatch.setattr(
        "qgsmith.features.project.setup.QgisProfileProbe.probe",
        lambda self, env: QgisProfiles(base, (other,)),
    )
    command = [
        "--project",
        "maps",
        "project",
        "setup",
        "--no-input",
        "--no-vscode",
    ]
    failed = runner.invoke(app, command)
    assert failed.exit_code == 1 and "No default QGIS profile" in failed.stderr
    assert not Path("maps/.qgsmith").exists()
    (base / "default").mkdir()
    monkeypatch.setattr(
        "qgsmith.features.project.setup.QgisDiscoveryService.probe_command",
        lambda self, command: environment,
    )
    monkeypatch.setattr(
        "qgsmith.features.project.setup.QgisProfileProbe.probe",
        lambda self, env: QgisProfiles(base, (other, default)),
    )
    marker = Path("maps/.venv/marker")
    marker.parent.mkdir()
    marker.write_bytes(b"existing environment")
    result = runner.invoke(app, command)
    assert result.exit_code == 0 and "profile default" in result.stderr
    config = Path("maps/.qgsmith/configure.json")
    stat = config.stat()
    result = runner.invoke(app, command)
    assert result.exit_code == 0
    assert config.stat().st_ino == stat.st_ino
    assert marker.read_bytes() == b"existing environment"
    assert not list((base / "default").iterdir())
