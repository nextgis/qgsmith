# SPDX-License-Identifier: GPL-2.0-or-later

import ast
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

from qgsmith.features.i18n.xml import DesignerForm


def qt5_form(data: bytes) -> bytes:
    """Flatten Qt Designer scoped enum members for PyQt5's uic parser.

    Only enum and flag values use this syntax. Translatable text, custom
    widget namespaces and the original Designer file must stay untouched.
    """
    root = DesignerForm(data).root
    changed = False
    for node in root.iter():
        if node.tag not in {"enum", "set"} or not node.text:
            continue
        value = "|".join(_qt5_member(v) for v in node.text.split("|"))
        if value != node.text:
            node.text = value
            changed = True
    return ET.tostring(root, encoding="utf-8") if changed else data


def _qt5_member(value: str) -> str:
    parts = value.strip().split("::")
    if (
        len(parts) == 3
        and parts[0]
        in {
            "Qt",
            "QAbstractItemView",
            "QDialogButtonBox",
            "QFrame",
            "QLayout",
            "QSizePolicy",
        }
        and all(part.isidentifier() for part in parts)
    ):
        return f"{parts[0]}::{parts[2]}"
    return value


def prepare(data: bytes) -> tuple[bytes, dict[str, str]]:
    form = DesignerForm(data)
    root = form.root
    if not form.by_id:
        return data, {}
    root.set("idbasedtr", "false")
    ids = {}
    listed = set(root.findall(".//stringlist/string"))
    prefix = "__QGSMITH_TR_"
    contents = ET.tostring(root, encoding="unicode")
    while prefix in contents:
        prefix += "_"
    for item, text in form.strings():
        identifier = item.get("id")
        if not identifier or not identifier.strip():
            raise ValueError(f"Missing Designer ID for {text!r}")
        token = f"{prefix}{len(ids)}__"
        ids[token] = identifier
        item.clear()
        if item in listed:
            # pyuic5 cannot serialize translation proxies inside Python lists.
            item.set("notr", "true")
        item.text = token
    return ET.tostring(root, encoding="utf-8"), ids


def generate(data: bytes, tool: str) -> str:
    if tool == "pyuic5":
        data = qt5_form(data)
    with TemporaryDirectory() as folder:
        path = Path(folder) / "form.ui"
        path.write_bytes(data)
        result = subprocess.run([tool, str(path)], capture_output=True)
    if result.returncode:
        raise ValueError(
            f"Qt Designer compiler failed (exit {result.returncode}); "
            "check the form and Qt tools"
        )
    text = result.stdout.decode("utf-8")
    return text.replace("\r\n", "\n").replace("\r", "\n")


class FormCode(ast.NodeTransformer):
    def __init__(self, ids: dict[str, str]):
        self.ids = ids
        self.remaining = set(ids)
        self.qt_import = False
        self.retranslate = False
        self.list_setters: list[ast.stmt] = []
        self.replaced_imports: set[str] = set()

    def visit_Import(self, node: ast.Import) -> ast.Import | None:
        node.names = [
            alias
            for alias in node.names
            if alias.name not in self.replaced_imports
        ]
        return node if node.names else None

    def visit_ImportFrom(self, node: ast.ImportFrom) -> ast.ImportFrom:
        package, _, submodule = (node.module or "").partition(".")
        if not node.level and package in ("PyQt5", "PyQt6"):
            node.module = "qgis.PyQt" + ("." + submodule if submodule else "")
            self.qt_import = True
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.FunctionDef:
        if node.name == "setupUi" and self.ids:
            node.body = [s for s in node.body if not self._move_list(s)]
        if node.name == "retranslateUi":
            self.retranslate = True
            self.generic_visit(node)
            node.body.extend(self.list_setters)
        return node

    def _move_list(self, statement: ast.stmt) -> bool:
        """Repeat translated list setters on each language change."""
        if not isinstance(statement, ast.Expr) or not isinstance(
            statement.value, ast.Call
        ):
            return False
        moved = False
        for arg in statement.value.args:
            if not isinstance(arg, ast.List):
                continue
            for index, value in enumerate(arg.elts):
                if (
                    isinstance(value, ast.Constant)
                    and value.value in self.remaining
                ):
                    arg.elts[index] = self._lookup(value.value)
                    moved = True
        if moved:
            self.list_setters.append(statement)
        return moved

    def visit_Call(self, node: ast.Call) -> ast.Call:
        if (
            not self.ids
            or not isinstance(node.func, ast.Name)
            or node.func.id != "_translate"
        ):
            self.generic_visit(node)
            return node
        source = node.args[1] if len(node.args) >= 2 else None
        if (
            not isinstance(source, ast.Constant)
            or source.value not in self.remaining
        ):
            raise ValueError("Unexpected translation in pyuic retranslateUi")
        return self._lookup(source.value)

    def _lookup(self, token: str) -> ast.Call:
        self.remaining.remove(token)
        return ast.Call(
            func=ast.Name(id="qtTrId", ctx=ast.Load()),
            args=[ast.Constant(value=self.ids[token])],
            keywords=[],
        )

    def render(
        self,
        code: str,
        runtime: str | None,
        name: str,
        resource_imports: list[tuple[str, str]] | None = None,
    ) -> str:
        self.replaced_imports = {name for name, _ in resource_imports or ()}
        tree = ast.parse(code)
        self.visit(tree)
        if not self.qt_import or not self.retranslate or self.remaining:
            raise ValueError("Unexpected pyuic output or missing translations")
        if runtime:
            tree.body.insert(
                0, ast.parse(f"from {runtime} import qtTrId").body[0]
            )
        if resource_imports:
            tree.body[:0] = ast.parse(
                "\n".join(statement for _, statement in resource_imports)
            ).body
        output = ast.unparse(tree)
        if any(token in output for token in self.ids):
            raise ValueError("Unresolved Designer translation")
        compile(output, name, "exec")
        header = f"# Form implementation generated by qgsmith from {name!r}"
        return f"{header}\n{output}\n"
