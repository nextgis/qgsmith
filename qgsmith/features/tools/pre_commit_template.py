# SPDX-License-Identifier: GPL-2.0-or-later

"""Pinned base preset owned by qgsmith."""

from typing import Any

PRE_COMMIT_HOOKS_REVISION = "v6.0.0"
RUFF_PRE_COMMIT_REVISION = "v0.16.5"
DETECT_SECRETS_REVISION = "v1.5.0"

QGSMITH_RUFF_CONFIGURATION: dict[str, Any] = {
    "target-version": "py37",
    "line-length": 79,
    "lint": {
        "select": [
            "C901",
            "E101",
            "E711",
            "E712",
            "E713",
            "E714",
            "E721",
            "E722",
            "E731",
            "E741",
            "E742",
            "E743",
            "E902",
            "F402",
            "F403",
            "F404",
            "F405",
            "F811",
            "F821",
            "F822",
            "F823",
            "F901",
            "W605",
            "S",
            "B",
            "I",
            "TID251",
            "UP",
        ],
        "mccabe": {"max-complexity": 10},
        "flake8-tidy-imports": {
            "banned-api": {
                "PyQt5": {"msg": "Import from qgis.PyQt."},
                "PyQt5.QtCore": {"msg": "Import from qgis.PyQt.QtCore."},
                "PyQt5.QtGui": {"msg": "Import from qgis.PyQt.QtGui."},
                "PyQt5.QtWidgets": {"msg": "Import from qgis.PyQt.QtWidgets."},
                "PyQt5.QtNetwork": {"msg": "Import from qgis.PyQt.QtNetwork."},
                "PyQt5.QtPrintSupport": {
                    "msg": "Import from qgis.PyQt.QtPrintSupport."
                },
                "PyQt5.QtSql": {"msg": "Import from qgis.PyQt.QtSql."},
                "PyQt5.QtSvg": {"msg": "Import from qgis.PyQt.QtSvg."},
                "PyQt5.QtTest": {"msg": "Import from qgis.PyQt.QtTest."},
                "PyQt5.QtXml": {"msg": "Import from qgis.PyQt.QtXml."},
                "PyQt5.QtQuickWidgets": {
                    "msg": "Import from qgis.PyQt.QtQuickWidgets."
                },
                "PyQt5.Qsci": {"msg": "Import from qgis.PyQt.Qsci."},
                "PyQt6": {"msg": "Import from qgis.PyQt."},
                "PyQt6.QtCore": {"msg": "Import from qgis.PyQt.QtCore."},
                "PyQt6.QtGui": {"msg": "Import from qgis.PyQt.QtGui."},
                "PyQt6.QtWidgets": {"msg": "Import from qgis.PyQt.QtWidgets."},
                "PyQt6.QtNetwork": {"msg": "Import from qgis.PyQt.QtNetwork."},
                "PyQt6.QtPrintSupport": {
                    "msg": "Import from qgis.PyQt.QtPrintSupport."
                },
                "PyQt6.QtSql": {"msg": "Import from qgis.PyQt.QtSql."},
                "PyQt6.QtSvg": {"msg": "Import from qgis.PyQt.QtSvg."},
                "PyQt6.QtTest": {"msg": "Import from qgis.PyQt.QtTest."},
                "PyQt6.QtXml": {"msg": "Import from qgis.PyQt.QtXml."},
                "PyQt6.QtQuickWidgets": {
                    "msg": "Import from qgis.PyQt.QtQuickWidgets."
                },
                "PyQt6.Qsci": {"msg": "Import from qgis.PyQt.Qsci."},
            }
        },
    },
    "format": {
        "quote-style": "double",
        "indent-style": "space",
        "line-ending": "lf",
        "skip-magic-trailing-comma": False,
        "docstring-code-format": True,
    },
}

QGSMITH_REPOSITORIES: tuple[dict[str, object], ...] = (
    {
        "repo": "https://github.com/pre-commit/pre-commit-hooks",
        "rev": PRE_COMMIT_HOOKS_REVISION,
        "hooks": [
            {"id": "check-added-large-files"},
            {"id": "check-case-conflict"},
            {
                "id": "check-json",
                "exclude": "(^|/)\\.vscode/.*\\.json$",
            },
            {"id": "check-merge-conflict"},
            {"id": "check-toml"},
            {"id": "check-yaml"},
            {"id": "end-of-file-fixer"},
            {"id": "mixed-line-ending", "args": ["--fix=lf"]},
            {"id": "trailing-whitespace"},
        ],
    },
    {
        "repo": "https://github.com/astral-sh/ruff-pre-commit",
        "rev": RUFF_PRE_COMMIT_REVISION,
        "hooks": [
            {"id": "ruff-check", "args": ["--fix"]},
            {"id": "ruff-format"},
        ],
    },
    {
        "repo": "https://github.com/Yelp/detect-secrets",
        "rev": DETECT_SECRETS_REVISION,
        "hooks": [
            {
                "id": "detect-secrets",
                "args": ["--disable-plugin", "IPPublicDetector"],
                "exclude": "(^|/)metadata\\.txt$|(^|/)\\.secrets\\.baseline$",
            }
        ],
    },
    {
        "repo": "local",
        "hooks": [
            {
                "id": "qgis-plugin-suspicious-files",
                "name": "Check QGIS plugin generated and binary files",
                "language": "fail",
                "entry": (
                    "Generated Qt artifacts or native binaries "
                    "must not be committed."
                ),
                "files": (
                    "(?i)(\\.(exe|dll|so|dylib|qm)$|"
                    "(?:^|/)(?:rc|[^/]+_rc)\\.py$)"
                ),
            }
        ],
    },
)
