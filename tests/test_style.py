# SPDX-License-Identifier: GPL-2.0-or-later

import ast
from pathlib import Path


def test_production_loop_bodies_are_at_most_ten_lines() -> None:
    package_root = Path(__file__).parents[1] / "qgsmith"
    violations: list[str] = []
    for source_path in package_root.rglob("*.py"):
        tree = ast.parse(
            source_path.read_text(encoding="utf-8"), filename=str(source_path)
        )
        for node in ast.walk(tree):
            if isinstance(node, (ast.For, ast.While)):
                end_line = node.body[-1].end_lineno
                if end_line is None:
                    violations.append(
                        f"{source_path}:{node.lineno} (unknown length)"
                    )
                    continue
                line_count = end_line - node.body[0].lineno + 1
                if line_count > 10:
                    violations.append(
                        f"{source_path}:{node.lineno} ({line_count} lines)"
                    )

    assert not violations, "Loop bodies exceed 10 lines:\n" + "\n".join(
        violations
    )
