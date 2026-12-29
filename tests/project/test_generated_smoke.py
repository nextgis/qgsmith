# SPDX-License-Identifier: GPL-2.0-or-later

import ast
import os
import subprocess
import sys

import pytest

from qgsmith.features.project.creation.initializer import (
    CreateOptions,
    ProjectInitializer,
)


def test_processing_provider_id_is_namespaced_without_normalization_collisions(
    tmp_path,
):
    initializer = ProjectInitializer()
    provider_ids = set()
    names = ("native", "Native", "my-tools", "my_tools")
    for name in names:
        plan = initializer.plan(
            tmp_path / name, CreateOptions(name, template="processing")
        )
        tree = ast.parse(plan.files[plan.source / "processing_provider.py"])
        method = next(
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef) and node.name == "id"
        )
        provider_id = ast.literal_eval(method.body[0].value)
        assert provider_id.startswith("qgsmith_")
        provider_ids.add(provider_id)
    assert len(provider_ids) == len(names)


@pytest.mark.parametrize("layout", ["flat", "src", "root"])
@pytest.mark.parametrize(
    "template", ["minimal", "processing", "dock", "dialog"]
)
def test_generated_smoke_checks_sources_and_factory(
    tmp_path, layout, template
):
    root = tmp_path / "different-checkout"
    initializer = ProjectInitializer()
    options = CreateOptions(
        "maps", template=template, layout=layout, with_tests=True
    )
    plan = initializer.plan(root, options)
    initializer.write(plan)
    # Isolate these tests from any QGIS on the pytest interpreter's path.
    (root / "tests/conftest.py").write_text(
        "import sys\nsys.modules['qgis'] = None\n", encoding="utf-8"
    )

    def run():
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"],
            cwd=root,
            env={**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )

    result = run()
    assert result.returncode == 0, result.stdout + result.stderr

    plugin = plan.source / "plugin.py"
    plugin.unlink()
    result = run()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Missing plugin source:" in result.stdout

    plugin.write_text(plan.files[plugin], encoding="utf-8")
    (plan.source / "__init__.py").write_text(
        'def classFactory(iface):\n    raise RuntimeError("factory broken")\n',
        encoding="utf-8",
    )
    # Provide an importable QGIS marker: the broken factory needs no bindings.
    (root / "tests/conftest.py").write_text(
        "import sys\nfrom types import ModuleType\n"
        "sys.modules['qgis'] = ModuleType('qgis')\n"
        "sys.modules['qgis.core'] = ModuleType('qgis.core')\n",
        encoding="utf-8",
    )
    result = run()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "RuntimeError: factory broken" in result.stdout
