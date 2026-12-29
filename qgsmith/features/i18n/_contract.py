# SPDX-License-Identifier: GPL-2.0-or-later

"""Read literal declarations from the plugin payload without importing QGIS."""

import ast
from pathlib import Path


def _literal(module: str, name: str):
    path = Path(__file__).with_name("runtime") / module
    for node in ast.parse(path.read_bytes(), filename=str(path)).body:
        if not isinstance(node, ast.Assign):
            continue
        if any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise ValueError(f"Missing runtime declaration {name} in {path}")


RUNTIME_VERSION: str = _literal("__init__.py", "__version__")
MANIFEST_VERSION: int = _literal("_runtime.py", "MANIFEST_VERSION")
RESERVED = frozenset(_literal("_markers.py", "RESERVED"))
