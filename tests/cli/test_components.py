# SPDX-License-Identifier: GPL-2.0-or-later

import json
import os
import shutil
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.features.qgis.models import QgisCommand, QgisEnvironment
from qgsmith.features.qgis.service import DiscoveryReport, QgisDiscoveryService

_UI = (
    '<ui version="4.0"><class>Panel</class>'
    '<widget class="QWidget" name="Panel"/>{}</ui>'
)
_TS = (
    '<TS version="2.1" language="{}"><context><name>Panel</name>'
    "<message><source>Map</source><translation>Map</translation></message>"
    "</context></TS>"
)


def run(*args: str):
    return CliRunner().invoke(app, list(args))


def data(result):
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)["data"]


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert run("project", "create", "maps").exit_code == 0
    root = tmp_path / "maps"
    monkeypatch.chdir(root)
    return root


def configure(content: str) -> None:
    with Path("pyproject.toml").open("a", encoding="utf-8") as file:
        file.write(content)


@pytest.mark.parametrize(
    "provider,path,repo",
    [
        ("github", ".github/workflows/plugin.yml", "owner/maps"),
        ("gitlab", ".gitlab-ci.yml", "gitlab.com/group/maps"),
    ],
)
def test_ci_platforms(project, provider, path, repo):
    args = ("tools", "setup", "--ci", provider)
    workflow = project / path
    assert run(*args, "--release").exit_code != 0
    assert not workflow.exists()
    assert run(*args).exit_code == 0
    assert "package publish" not in workflow.read_text()
    assert run("tools", "check", "--ci", provider).exit_code == 0
    configure(
        f'\n[tool.qgsmith.publish.{provider}]\nprovider="{provider}"\n'
        f'repository="{repo}"\ntag="v{{version}}"\n'
    )
    assert run(*args, "--release", "--yes").exit_code == 0
    text = workflow.read_text()
    assert "forgejo.org" not in text and "git.nautilus.so" not in text
    assert text.count("package build") == 1
    assert f"--target {provider} --yes" in text
    config = yaml.load(text, Loader=yaml.BaseLoader)
    if provider == "github":
        assert config["on"]["push"]["tags"] == ["v*"]
        assert config["permissions"]["contents"] == "read"
        assert config["jobs"]["release"]["permissions"]["contents"] == "write"
        assert config["jobs"]["release"]["needs"] == ["build", "desktop"]
    else:
        assert config["release"]["needs"] == ["build", "desktop"]
        assert (
            config["build"]["artifacts"]["reports"]["dotenv"] == "plugin.env"
        )
        assert config["desktop"]["parallel"]["matrix"][0]["QGIS_VERSION"] == [
            "3.44",
            "4.4",
        ]
    assert data(run(*args, "--release", "--json"))["completed"][provider] == []


def test_forgejo_preview_and_update(project):
    args = ("tools", "setup", "--ci", "forgejo")
    root = project / ".forgejo"
    assert (
        len(data(run(*args, "--dry-run", "--json"))["tools"][0]["paths"]) == 3
    )
    assert "plugin.yml" in run(*args, "--diff").output
    assert not root.exists()
    assert run("tools", "check", "--ci", "forgejo").exit_code == 1
    assert run(*args, "--release").exit_code != 0
    assert run(*args).exit_code == 0
    workflow = root / "workflows/plugin.yml"
    assert run("tools", "check", "--ci", "forgejo").exit_code == 0
    assert "forgejo" in run("tools", "list").output
    jobs = yaml.safe_load(workflow.read_text())["jobs"]
    assert set(jobs) == {"build", "desktop"}
    assert jobs["desktop"]["strategy"]["matrix"]["version"] == ["3.44", "4.4"]
    assert data(run(*args, "--json"))["completed"]["forgejo"] == []
    workflow.write_text("custom")
    (root / "setup.sh").unlink()
    refused = run(*args, "--no-input")
    assert refused.exit_code != 0 and "--yes" in refused.output
    assert (
        workflow.read_text() == "custom" and not (root / "setup.sh").exists()
    )
    configure(
        '\n[tool.qgsmith.publish.forgejo]\nprovider="forgejo"\n'
        'server="https://git.example.org"\nrepository="owner/maps"\n'
    )
    assert run(*args, "--release", "--yes").exit_code == 0
    jobs = yaml.safe_load(workflow.read_text())["jobs"]
    assert jobs["release"]["needs"] == ["build", "desktop"]
    assert "package build" not in str(jobs["release"])
    assert "needs.build.outputs.sha256" in str(jobs["release"])


def test_forgejo_symlink(project, tmp_path):
    (project / ".forgejo").symlink_to(tmp_path, target_is_directory=True)
    assert run("tools", "setup", "--ci", "forgejo", "--yes").exit_code != 0
    assert not (tmp_path / "setup.sh").exists()


@pytest.mark.skipif(
    not shutil.which("pyuic6") or not shutil.which("rcc"),
    reason="Qt tools required",
)
def test_component_check_and_compile_share_protected_build(project):
    Path("panel.ui").write_text(
        _UI.format('<resources><include location="icons.qrc"/></resources>')
    )
    Path("icon.svg").write_text("<svg/>")
    Path("icons.qrc").write_text(
        '<RCC><qresource prefix="/maps"><file>icon.svg</file>'
        "</qresource></RCC>"
    )
    configure("""
[tool.qgsmith.forms]
files=["panel.ui"]
[tool.qgsmith.resources]
files=["icons.qrc"]
[[tool.qgsmith.resources.collections]]
name="actions"
prefix="/actions"
files=["icon.svg"]
""")
    assert data(run("forms", "list", "--json"))[0]["status"] == "missing"
    assert data(run("forms", "check", "panel.ui", "--json"))["paths"] == [
        "build/maps/ui_panel.py"
    ]
    rows = data(run("resources", "list", "--json"))
    assert [row["kind"] for row in rows] == ["qrc", "toml"]
    assert rows[0]["entries"] == [
        {"source": "icon.svg", "qtPath": ":/maps/icon.svg", "size": 6}
    ]
    assert run("resources", "check").exit_code == 0
    assert not Path("build").exists()
    assert run("forms", "compile").exit_code == 0
    assert run("resources", "compile", "icons.qrc").exit_code == 0
    assert not Path("build/maps/actions_rc.py").exists()
    assert run("resources", "compile").exit_code == 0
    assert (
        "from qgis.PyQt import QtCore"
        in Path("build/maps/actions_rc.py").read_text()
    )
    assert data(run("forms", "list", "--json"))[0]["status"] == "current"
    future = Path("build/maps/actions_rc.py").stat().st_mtime + 10
    os.utime("icon.svg", (future, future))
    assert data(run("resources", "list", "--json"))[1]["status"] == "current"
    assert run("resources", "compile").exit_code == 0
    assert data(run("resources", "list", "--json"))[1]["status"] == "current"
    Path("icon.svg").write_text("<svg>new</svg>")
    assert data(run("resources", "list", "--json"))[1]["status"] == "outdated"
    output = Path("build/maps/actions_rc.py")
    output.write_text("user changes")
    for action in ("check", "compile"):
        failed = run("resources", action)
        assert (
            failed.exit_code == 1 and "Unmanaged build file" in failed.stderr
        )
        assert output.read_text() == "user changes"


@pytest.mark.skipif(not shutil.which("rcc"), reason="Qt rcc required")
def test_resource_inventory_detects_removal_from_glob_and_qrc_directory(
    project,
):
    Path("assets").mkdir()
    Path("assets/icon.svg").write_text("<svg/>")
    Path("icons.qrc").write_text(
        "<RCC><qresource><file>assets</file></qresource></RCC>"
    )
    configure("""
[tool.qgsmith.resources]
files=["icons.qrc"]
[[tool.qgsmith.resources.collections]]
name="actions"
prefix="/actions"
files=["assets/*.svg"]
""")
    assert run("resources", "compile").exit_code == 0
    assert [
        row["status"] for row in data(run("resources", "list", "--json"))
    ] == ["current", "current"]
    Path("assets/icon.svg").unlink()
    assert [
        row["status"] for row in data(run("resources", "list", "--json"))
    ] == ["outdated", "outdated"]
    assert run("resources", "compile").exit_code == 0
    assert [
        row["status"] for row in data(run("resources", "list", "--json"))
    ] == ["current", "current"]


@pytest.mark.skipif(
    not all(shutil.which(tool) for tool in ("pyuic6", "lrelease", "lconvert")),
    reason="Qt tools required",
)
def test_forms_and_qm_standalone_and_project_share_fingerprints(project):
    configure("""
[tool.qgsmith.forms]
files=["panel.ui"]
[tool.qgsmith.i18n]
files=["de.ts"]
metadata=false
""")
    form = Path("panel.ui")
    form.write_text(_UI.format(""))
    catalog = Path("de.ts")
    catalog.write_text(_TS.format("de"))
    for group, source, artifact in (
        ("forms", form, Path("build/maps/ui_panel.py")),
        ("i18n", catalog, Path("build/maps/de.qm")),
    ):
        compiled = run(group, "compile")
        assert compiled.exit_code == 0, compiled.output
        before = artifact.stat().st_mtime_ns
        os.utime(source, ns=(before + 10_000_000, before + 10_000_000))
        assert run(group, "compile").exit_code == 0
        assert data(run(group, "list", "--json"))[0]["status"] == "current"
        assert artifact.stat().st_mtime_ns == before
    assert run("project", "build", "--force").exit_code == 0
    assert data(run("forms", "list", "--json"))[0]["status"] == "current"
    assert data(run("i18n", "list", "--json"))[0]["status"] == "current"


@pytest.mark.skipif(not shutil.which("rcc"), reason="Qt rcc required")
def test_qrc_link_swap_invalidates_build_and_list(project):
    for color in ("red", "blue"):
        Path(f"{color}.svg").write_text(f"<svg>{color}</svg>")
    first, second = Path("a.svg"), Path("b.svg")
    try:
        first.symlink_to("red.svg")
        second.symlink_to("blue.svg")
    except OSError:
        pytest.skip("File symlinks unavailable")
    Path("icons.qrc").write_text(
        "<RCC><qresource><file>a.svg</file><file>b.svg</file></qresource></RCC>"
    )
    configure('\n[tool.qgsmith.resources]\nfiles=["icons.qrc"]\n')
    target = Path("build/maps/icons_rc.py")
    assert run("project", "build").exit_code == 0
    old = target.read_bytes()
    for link, color in ((first, "blue"), (second, "red")):
        link.unlink()
        link.symlink_to(f"{color}.svg")
    assert data(run("resources", "list", "--json"))[0]["status"] == "outdated"
    assert run("project", "build").exit_code == 0
    updated = target.read_bytes()
    assert updated != old
    assert data(run("resources", "list", "--json"))[0]["status"] == "current"
    assert run("project", "build", "--force").exit_code == 0
    assert target.read_bytes() == updated


def test_component_checks_conflicts_and_missing_form_reference(project):
    Path("panel.ui").write_text(
        _UI.format('<resources><include location="missing.qrc"/></resources>')
    )
    configure('\n[tool.qgsmith.forms]\nfiles=["panel.ui"]\n')
    missing = run("forms", "check")
    assert missing.exit_code == 1 and "Missing Qt resource" in missing.stderr
    Path("ui_panel.py").write_text("user changes")
    conflict = run("forms", "check")
    assert conflict.exit_code == 1 and "Output conflict" in conflict.stderr
    assert Path("ui_panel.py").read_text() == "user changes"
    assert not Path("build").exists()


@pytest.mark.skipif(not shutil.which("pyuic6"), reason="Qt tool required")
def test_form_without_resource_includes_can_use_qgis_icons(project):
    qt_path = ":/images/themes/default/mActionZoomIn.svg"
    Path("panel.ui").write_text(
        '<ui version="4.0"><class>Panel</class>'
        '<widget class="QWidget" name="Panel">'
        '<widget class="QLabel" name="label"><property name="pixmap">'
        f"<pixmap>{qt_path}</pixmap></property></widget>"
        "</widget><resources/></ui>"
    )
    Path("icon.svg").write_text("<svg/>")
    configure("""
[tool.qgsmith.forms]
files=["panel.ui"]
[[tool.qgsmith.resources.collections]]
name="actions"
prefix="/actions"
files=["icon.svg"]
""")
    checked = run("forms", "check")
    assert checked.exit_code == 0, checked.output
    compiled = run("forms", "compile")
    assert compiled.exit_code == 0, compiled.output
    assert qt_path in Path("build/maps/ui_panel.py").read_text()


@pytest.mark.parametrize("status", ["obsolete", "vanished", "unfinished"])
def test_i18n_list_requires_id_output_only_for_active_ids(project, status):
    configure("""
[tool.qgsmith.i18n]
catalogs=[{files=["de.ts"], lookup="id"}]
""")
    Path("de.ts").write_text(
        _TS.format("de")
        .replace("<message>", '<message id="maps.open">')
        .replace("<translation>", f'<translation type="{status}">')
    )
    [row] = data(run("i18n", "list", "--json"))
    if status == "unfinished":
        assert row["outputs"] == [
            {"path": "build/maps/de_id.qm", "status": "missing"}
        ]
    else:
        assert row["outputs"] == []
        assert row["status"] == "not compiled"


def test_i18n_list_and_remove_review_cancel_and_apply(project, monkeypatch):
    configure('\n[tool.qgsmith.i18n]\nfiles=["*.ts"]\n')
    for language in ("de", "ru"):
        Path(f"{language}.ts").write_text(_TS.format(language))
    rows = data(run("i18n", "list", "--json"))
    assert [(row["language"], row["status"]) for row in rows] == [
        ("de", "missing"),
        ("ru", "missing"),
    ]
    preview = data(run("i18n", "remove", "de", "--dry-run", "--json"))
    assert preview["removed"] == [] and preview["catalogs"][0]["messages"] == 1
    assert run("i18n", "remove", "de", "--no-input").exit_code == 2
    monkeypatch.setattr(
        "qgsmith.cli.runtime.Output.can_prompt",
        lambda self, no_input: not no_input,
    )
    cancelled = CliRunner().invoke(app, ["i18n", "remove", "de"], input="n\n")
    assert cancelled.exit_code == 1 and "1 messages" in cancelled.stderr
    assert Path("de.ts").exists()
    result = data(run("i18n", "remove", "de", "--yes", "--json"))
    assert result["removed"] == [str(project / "de.ts")]
    assert not Path("de.ts").exists() and Path("ru.ts").exists()


def test_i18n_remove_rechecks_reviewed_contents(project, monkeypatch):
    configure('\n[tool.qgsmith.i18n]\nfiles=["de.ts"]\n')
    target = Path("de.ts")
    target.write_text(_TS.format("de"))

    def modify(*args, **kwargs):
        target.write_text("concurrent edit")
        return True

    monkeypatch.setattr(
        "qgsmith.cli.runtime.Output.can_prompt", lambda self, no_input: True
    )
    monkeypatch.setattr("qgsmith.cli.commands.i18n.typer.confirm", modify)
    result = run("i18n", "remove", "de")
    assert result.exit_code == 1 and "Concurrent change" in result.stderr
    assert target.read_text() == "concurrent edit"


def test_i18n_remove_reports_partial_results_for_named_domains(
    project, monkeypatch
):
    configure("""
[tool.qgsmith.i18n.domains.first]
include=["plugin.py"]
files=["first.ts"]
[tool.qgsmith.i18n.domains.second]
include=["__init__.py"]
files=["second.ts"]
""")
    for path in ("first.ts", "second.ts"):
        Path(path).write_text(_TS.format("de"))
    preview = data(
        run(
            "i18n", "remove", "de", "--domain", "second", "--dry-run", "--json"
        )
    )
    assert [item["domain"] for item in preview["catalogs"]] == ["second"]
    config = Path("pyproject.toml").read_bytes()
    unlink = Path.unlink

    def fail(path, *args, **kwargs):
        if path.name == "second.ts":
            raise PermissionError("test write protection")
        unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail)
    result = run("i18n", "remove", "de", "--yes", "--json")
    assert result.exit_code == 3, result.output
    partial = json.loads(result.stdout)["data"]
    assert partial["removed"] == [str(project / "first.ts")]
    assert not Path("first.ts").exists() and Path("second.ts").exists()
    assert Path("pyproject.toml").read_bytes() == config


@pytest.fixture
def flatpak_runtime(project, monkeypatch):
    runtime = QgisEnvironment(
        QgisCommand(project / "qgis"),
        project,
        project / "plugins",
        "3.44",
        QgisCommand(project / "flatpak", ("run", "qgis")),
        "3.12",
        "6",
        "test",
    )

    monkeypatch.setattr(
        QgisDiscoveryService,
        "discover_with_report",
        lambda self: DiscoveryReport((), (runtime,)),
    )


def test_tools_all_preview_diff_and_check_never_apply(
    project, monkeypatch, flatpak_runtime
):
    def forbidden(*args, **kwargs):
        pytest.fail("preview or check attempted a side effect")

    monkeypatch.setattr(
        "qgsmith.features.tools.gitignore.GithubGitignoreSource.fetch",
        forbidden,
    )
    monkeypatch.setattr(
        "qgsmith.features.tools.pre_commit.PreCommitHookInstaller.install",
        forbidden,
    )
    before = {
        path: path.read_bytes()
        for path in project.rglob("*")
        if path.is_file()
    }
    with monkeypatch.context() as patch:
        patch.setattr(QgisDiscoveryService, "discover_with_report", forbidden)
        plan = data(
            run("tools", "setup", "--all", "--install", "--dry-run", "--json")
        )
        assert len(plan["tools"]) == 4 and plan["hooksRequested"]
        assert run("tools", "setup", "vscode", "--all").exit_code == 2
        assert len(data(run("tools", "list", "--json"))) == 4
        assert run("tools", "check", "gitignore").exit_code == 1
    monkeypatch.setattr(
        "qgsmith.features.tools.gitignore.GithubGitignoreSource.fetch",
        lambda self, name: "*.cache",
    )
    diff = data(
        run("tools", "setup", "--all", "--diff", "--dry-run", "--json")
    )
    assert len(diff["tools"]) == 4
    vscode = diff["tools"][0]["files"]
    assert any(item["path"].startswith(".qgsmith/python-") for item in vscode)
    assert any(
        "python.defaultInterpreterPath" in item["diff"] for item in vscode
    )
    assert {
        path: path.read_bytes()
        for path in project.rglob("*")
        if path.is_file()
    } == before
    assert not Path(".qgsmith").exists() and not Path(".vscode").exists()
    assert run("tools", "setup", "--all").exit_code == 0
    assert Path(".vscode/settings.json").is_file()
    assert Path(".pre-commit-config.yaml").is_file()
    assert Path(".qgsmith").is_dir()
    assert run("tools", "check", "gitignore").exit_code == 0


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions required")
def test_tools_diff_and_check_detect_non_executable_wrapper(flatpak_runtime):
    setup = ("tools", "setup", "vscode")
    assert run(*setup).exit_code == 0
    (wrapper,) = Path(".qgsmith").glob("python-*.sh")
    content = wrapper.read_bytes()
    wrapper.chmod(0o644)

    diff = data(run(*setup, "--diff", "--json"))["tools"][0]["files"]
    assert diff == [
        {
            "path": wrapper.as_posix(),
            "changed": True,
            "diff": f"Mode change: {wrapper}\nold mode 0644\nnew mode 0755",
        }
    ]
    assert f"Mode change: {wrapper}" in run(*setup, "--diff").stdout
    assert wrapper.stat().st_mode & 0o777 == 0o644
    assert wrapper.read_bytes() == content
    assert run("tools", "check", "vscode").exit_code == 1
    assert run(*setup).exit_code == 0
    assert wrapper.stat().st_mode & 0o777 == 0o755
    assert wrapper.read_bytes() == content
    assert run("tools", "check", "vscode").exit_code == 0


@pytest.mark.parametrize("existing_wrapper", [False, True])
def test_tools_setup_preserves_wrapper_if_settings_cannot_be_written(
    flatpak_runtime, monkeypatch, existing_wrapper
):
    setup = ("tools", "setup", "vscode")
    files = data(run(*setup, "--diff", "--json"))["tools"][0]["files"]
    [wrapper] = (
        Path(file["path"])
        for file in files
        if file["path"].startswith(".qgsmith/python-")
    )
    if existing_wrapper:
        wrapper.parent.mkdir()
        wrapper.write_bytes(b"old wrapper\n")
        wrapper.chmod(0o644)
    replace = os.replace

    def fail_settings(source, destination):
        if Path(destination).name == "settings.json":
            raise PermissionError("simulated settings write failure")
        replace(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_settings)
        failed = run(*setup)
    assert failed.exit_code == 1, failed.output
    assert "simulated settings write failure" in failed.stderr
    if existing_wrapper:
        assert wrapper.read_bytes() == b"old wrapper\n"
        if os.name != "nt":
            assert wrapper.stat().st_mode & 0o777 == 0o644
    else:
        assert not wrapper.exists()
    assert not Path(".vscode/settings.json").exists()
    assert not Path(".vscode/launch.json").exists()
    assert run(*setup).exit_code == 0


def test_tools_setup_rolls_back_settings_if_wrapper_cannot_be_written(
    flatpak_runtime, monkeypatch
):
    replace = os.replace

    def fail_wrapper(source, destination):
        if Path(destination).name.startswith("python-"):
            raise PermissionError("simulated wrapper write failure")
        replace(source, destination)

    monkeypatch.setattr(os, "replace", fail_wrapper)
    failed = run("tools", "setup", "vscode")
    assert failed.exit_code == 1, failed.output
    assert "simulated wrapper write failure" in failed.stderr
    assert not Path(".vscode/settings.json").exists()
    assert not Path(".vscode/launch.json").exists()
    assert not list(Path(".qgsmith").glob("python-*"))
