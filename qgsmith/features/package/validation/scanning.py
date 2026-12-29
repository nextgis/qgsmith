# SPDX-License-Identifier: GPL-2.0-or-later

"""Run offline scanners against unpacked files without loading plugin code."""

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path


class ArchiveScanError(RuntimeError):
    """An archive scan could not finish or reported a finding."""


def _run(root: Path, module: str, *args: str) -> bytes:
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-m", module, *args],
            cwd=root,
            capture_output=True,
            timeout=180,
        )
    except subprocess.TimeoutExpired as exc:
        raise ArchiveScanError(f"{module} timed out") from exc
    if result.returncode or result.stderr.strip():
        raise ArchiveScanError(
            f"{module} failed; check the installation of qgsmith[check]"
        )
    return result.stdout


def scan_secrets(root: Path) -> None:
    data = _run(
        root, "detect_secrets", "scan", "--all-files", "--no-verify", "."
    )
    report = json.loads(data)
    if not report.get("plugins_used") or not isinstance(
        report.get("results"), dict
    ):
        raise ArchiveScanError("Invalid detect-secrets report")
    issues = [
        f"{filename}:{item['line_number']} {item['type']}"
        for filename, findings in report["results"].items()
        for item in findings
    ]
    if issues:
        raise ArchiveScanError("detect-secrets failed:\n" + "\n".join(issues))


def style_report(root: Path) -> str:
    try:
        data = _run(
            root,
            "flake8",
            "--isolated",
            "--exit-zero",
            "-j1",
            "--format=%(code)s",
            ".",
        )
    except ArchiveScanError as exc:
        return str(exc)
    counts = Counter(data.decode().splitlines())
    return ", ".join(f"{key}: {value}" for key, value in counts.most_common())
