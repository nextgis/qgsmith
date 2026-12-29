# SPDX-License-Identifier: GPL-2.0-or-later

import json
from dataclasses import asdict
from pathlib import Path

import pytest
from typer.testing import CliRunner

from qgsmith.cli.app import app
from qgsmith.features.i18n.catalogs.project import analyze
from qgsmith.features.i18n.catalogs.reader import read_catalog
from qgsmith.features.i18n.model import Analysis, TextKey
from qgsmith.features.project.context import ProjectLocator

Case = tuple[list[str], str, set[TextKey]]


def aliases(over: bool) -> Case:
    depth = 32 + over
    lines = [
        'v1 = "Value"',
        *(f"v{i} = v{i - 1}" for i in range(2, depth + 1)),
    ]
    return lines, f"v{depth}", {TextKey("P", "Value")}


def nested(over: bool) -> Case:
    depth = 32 + over
    return [], '"a"' + ' + "b"' * depth, {TextKey("P", "a" + "b" * depth)}


def budget(over: bool) -> Case:
    # Each doubling reuses the previous expression on both sides: 1023 visits.
    lines = ['v0 = "x"', *(f"v{i + 1} = v{i} + v{i}" for i in range(9))]
    return lines, 'v9 + ""' if over else "v9", {TextKey("P", "x" * 512)}


@pytest.fixture
def catalogs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("pyproject.toml").write_text("""[project]
name="demo"
[tool.qgsmith.i18n]
files=["ru.ts","de.xlf"]""")
    Path("ru.ts").write_text(
        """<TS version="2.1" language="ru" sourcelanguage="en">
<context><name>P</name><message><source>Keep</source>
<translation>Сохранить</translation></message></context></TS>""",
        encoding="utf-8",
    )
    Path("de.xlf").write_text("""<xliff version="1.2"
xmlns="urn:oasis:names:tc:xliff:document:1.2"><file original="main.py"
source-language="en" target-language="de" datatype="plaintext"><body>
<group restype="x-trolltech-linguist-context" resname="P">
<trans-unit id="keep" approved="yes"><source>Keep</source>
<target>Behalten</target></trans-unit></group></body></file></xliff>""")
    return tmp_path


@pytest.mark.parametrize("over", [False, True], ids=["at-limit", "over-limit"])
@pytest.mark.parametrize(
    ("case", "reason"),
    [
        (aliases, "Cyclic alias or resolution depth exceeded"),
        (nested, "Value resolution depth exceeded"),
        (budget, "Value expansion limit exceeded"),
    ],
)
def test_expansion_limits(catalogs, case, reason, over):
    lines, expression, keys = case(over)
    Path("main.py").write_text(
        "\n".join(
            [
                *lines,
                f'QCoreApplication.translate("P", {expression})',
                'QCoreApplication.translate("P", "Keep")',
                'QCoreApplication.translate("P", "New")',
            ]
        )
    )
    before = {p: p.read_bytes() for p in catalogs.iterdir()}
    result = analyze(ProjectLocator().discover(), catalog_action="compare")
    keep = TextKey("P", "Keep")
    added = {TextKey("P", "New")} | (set() if over else keys)
    assert result.complete is not over
    assert set(result.messages) == added | {keep}
    assert set(result.catalogs.plans) == {"ru.ts", "de.xlf"}
    for plan in result.catalogs.plans.values():
        assert plan["added"] == sorted(added, key=repr)
        assert plan["unchanged"] == [keep] and not plan["vanished"]
    if over:
        (issue,) = result.diagnostics
        assert (issue.code, issue.reason) == ("I18N003", reason)
        assert (
            issue.location.path == "main.py"
            and issue.location.line == len(lines) + 1
        )
    else:
        assert not result.diagnostics
    check_cli(result, catalogs, before)


@pytest.mark.parametrize("index", ["1", "mode"])
@pytest.mark.parametrize("marked", [False, True])
def test_deferred_translation(catalogs, index, marked):
    values = ['"One"', '"Two"', '"Two"']
    if marked:
        values = [f'noop("P", {value})' for value in values]
    Path("main.py").write_text(f"""from qgis.PyQt.QtCore import (
    QCoreApplication, QT_TRANSLATE_NOOP as noop)
def label(mode):
    filters = {{1: {values[0]}, 2: {values[1]}, 3: {values[2]}}}
    return QCoreApplication.translate("P", filters[{index}])
QCoreApplication.translate("P", "Keep")
QCoreApplication.translate("P", "New")""")
    before = {p: p.read_bytes() for p in catalogs.iterdir()}
    result = analyze(ProjectLocator().discover(), catalog_action="compare")
    assert result.complete is marked
    expected = {TextKey("P", "Keep"), TextKey("P", "New")}
    if marked:
        expected.update({TextKey("P", "One"), TextKey("P", "Two")})
        assert not result.diagnostics
        assert len(result.messages[TextKey("P", "Two")].locations) == 2
    else:
        (issue,) = result.diagnostics
        assert (issue.code, issue.location.line) == ("I18N003", 5)
        assert "QT_TRANSLATE_NOOP" in issue.fix
    assert set(result.messages) == expected
    check_cli(result, catalogs, before)


def check_cli(result: Analysis, root: Path, before: dict[Path, bytes]) -> None:
    runner = CliRunner()
    for args in [("check",), ("update", "--dry-run"), ("update",)]:
        run = runner.invoke(app, ["i18n", *args, "--format", "json"])
        assert run.exit_code == int(not result.complete), run.exception
        report = json.loads(run.stdout)
        assert report["complete"] == result.complete
        assert report["messages"] == [asdict(m) for m in result.all_messages()]
        assert report["catalogs"] == json.loads(
            json.dumps(result.catalogs.plans, default=asdict)
        )
        assert report["diagnostics"] == json.loads(
            json.dumps(result.diagnostics, default=asdict)
        )
        if not result.complete or args != ("update",):
            assert report["updated"] == []
            assert {p: p.read_bytes() for p in root.iterdir()} == before
        else:
            assert set(report["updated"]) == set(result.catalogs.plans)
    if not result.complete:
        return
    for path, translation in [("ru.ts", "Сохранить"), ("de.xlf", "Behalten")]:
        entries = read_catalog(Path(path).read_bytes()).entries
        assert set(entries) == set(result.messages)
        assert entries[TextKey("P", "Keep")].translations == (translation,)
