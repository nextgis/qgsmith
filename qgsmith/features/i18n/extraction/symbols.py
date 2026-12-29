# SPDX-License-Identifier: GPL-2.0-or-later

import ast
import io
import tokenize
from dataclasses import dataclass, field

from ..model import Location


@dataclass
class Scope:
    """Resolve lexical bindings while retaining conflicting definitions."""

    name: str
    parent: "Scope | None" = None
    owner: str = ""
    annotations: dict[str, ast.expr] = field(default_factory=dict)
    bindings: dict[str, str | ast.expr | None] = field(default_factory=dict)
    ambiguous: dict[str, list[str | ast.expr | None]] = field(
        default_factory=dict
    )

    def bind(self, name: str, value: str | ast.expr | None) -> None:
        if name in self.bindings:
            self.ambiguous.setdefault(name, [self.bindings[name]]).append(
                value
            )
        self.bindings[name] = None if name in self.bindings else value

    def defining_scope(self, name: str) -> "Scope | None":
        if name in self.bindings:
            return self
        return self.parent.defining_scope(name) if self.parent else None

    def lookup(self, name: str) -> str | ast.expr | None:
        scope = self.defining_scope(name)
        return scope.bindings[name] if scope else name


class Index(ast.NodeVisitor):
    """Index plugin modules and verified runtime symbols without imports."""

    def __init__(self) -> None:
        self.modules: dict[str, Scope] = {}
        self.runtime_modules: set[str] = set()
        self.instance_fields: dict[tuple[str, str], ast.expr | None] = {}
        self.classes: dict[str, ast.ClassDef] = {}
        self.functions: dict[str, ast.FunctionDef] = {}
        self.scopes: dict[ast.AST, Scope] = {}
        self.parents: dict[ast.AST, ast.AST] = {}
        self.locations: dict[ast.AST, Location] = {}
        self.comments: dict[tuple[str, int], str] = {}
        self.calls: list[ast.Call] = []
        self.expansions = 0

    def runtime(self, module: str, bindings: dict[str, str]) -> None:
        """Register a verified runtime without analyzing its implementation."""
        scope = Scope(module)
        self.modules[module] = scope
        self.runtime_modules.add(module)
        for name, target in bindings.items():
            scope.bind(name, target)

    def module(self, name: str, path: str, text: str) -> None:
        tree = ast.parse(text, path)
        self.path = path
        self.lines = text.split("\n")
        self.package = (
            name.split(".")
            if path.endswith("__init__.py")
            else name.split(".")[:-1]
        )
        self.scope = self.modules[name] = Scope(name)
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if (
                token.type == tokenize.COMMENT
                and not token.line[: token.start[1]].strip()
                and token.string.startswith(("#:", "#%", "#=", "#~", "#@"))
            ):
                self.comments[path, token.start[0]] = token.string
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                self.parents[child] = node
        self.visit(tree)

    def visit(self, node: ast.AST) -> None:
        self.scopes[node] = self.scope
        if isinstance(node, (ast.expr, ast.stmt)):
            prefix = self.lines[node.lineno - 1].encode()[: node.col_offset]
            self.locations[node] = Location(
                self.path, node.lineno, len(prefix.decode()) + 1
            )
        super().visit(node)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            first = alias.name.split(".")[0]
            self.scope.bind(
                alias.asname or first, alias.name if alias.asname else first
            )

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        prefix = (
            self.package[: len(self.package) - node.level + 1]
            if node.level
            else []
        )
        if node.module:
            prefix = [*prefix, node.module]
        for alias in node.names:
            self.scope.bind(
                alias.asname or alias.name, ".".join([*prefix, alias.name])
            )

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        outer = self.scope
        name = f"{outer.name}.{node.name}"
        outer.bind(node.name, name)
        self.classes[name] = node
        for expression in (*node.decorator_list, *node.bases, *node.keywords):
            self.visit(expression)
        self.scope = Scope(name, outer, name)
        for statement in node.body:
            self.visit(statement)
        self.scope = outer

    def visit_FunctionDef(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        outer = self.scope
        name = f"{outer.name}.{node.name}"
        outer.bind(node.name, name)
        if isinstance(node, ast.FunctionDef):
            self.functions[name] = node
        for expression in (*node.decorator_list, node.args, node.returns):
            if expression is not None:
                self.visit(expression)
        self.scope = Scope(
            name,
            outer.parent if outer.name in self.classes else outer,
            outer.owner,
        )
        for arg in ast.walk(node.args):
            if isinstance(arg, ast.arg):
                if arg.annotation is not None:
                    self.scope.annotations[arg.arg] = arg.annotation
                self.scope.bind(
                    arg.arg,
                    outer.owner
                    if arg.arg in ("self", "cls") and outer.owner
                    else None,
                )
        for statement in node.body:
            self.visit(statement)
        self.scope = outer

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, node: ast.Lambda) -> None:
        outer = self.scope
        self.scope = Scope(outer.name + ".<lambda>", outer, outer.owner)
        for arg in ast.walk(node.args):
            if isinstance(arg, ast.arg):
                self.scope.bind(arg.arg, None)
        self.generic_visit(node)
        self.scope = outer

    def visit_ListComp(
        self,
        node: ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp,
    ) -> None:
        outer = self.scope
        self.scope = Scope(outer.name + ".<comprehension>", outer, outer.owner)
        self.generic_visit(node)
        self.scope = outer

    visit_SetComp = visit_ListComp
    visit_DictComp = visit_ListComp
    visit_GeneratorExp = visit_ListComp

    def visit_Attribute(self, node: ast.Attribute) -> None:
        owner = self.scope.owner
        if (
            owner
            and isinstance(node.value, ast.Name)
            and node.value.id == "self"
            and isinstance(node.ctx, (ast.Store, ast.Del))
        ):
            key = (owner, node.attr)
            parent = self.parents[node]
            value = None
            if (
                self.scope.name == owner + ".__init__"
                and key not in self.instance_fields
                and isinstance(parent, (ast.Assign, ast.AnnAssign))
            ):
                value = parent.value
            self.instance_fields[key] = value
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            parent = self.parents[node]
            self.scope.bind(
                node.id,
                parent.value
                if isinstance(parent, (ast.Assign, ast.AnnAssign))
                else None,
            )

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            self.scope.bind(node.name, None)
        self.generic_visit(node)

    def visit_MatchAs(self, node: ast.MatchAs) -> None:
        if node.name:
            self.scope.bind(node.name, None)
        self.generic_visit(node)

    def visit_MatchStar(self, node: ast.MatchStar) -> None:
        if node.name:
            self.scope.bind(node.name, None)

    def visit_MatchMapping(self, node: ast.MatchMapping) -> None:
        if node.rest:
            self.scope.bind(node.rest, None)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        self.calls.append(node)
        self.generic_visit(node)

    def resolve(self, node: ast.expr, depth: int = 0) -> str | ast.expr | None:
        if depth > 32:
            raise ValueError("Cyclic alias or resolution depth exceeded")
        if isinstance(node, ast.Attribute):
            base = self.resolve(node.value, depth + 1)
            if isinstance(base, str):
                return self._canonical(f"{base}.{node.attr}", depth + 1)
            return None
        if not isinstance(node, ast.Name):
            return node
        value = self.scopes[node].lookup(node.id)
        if isinstance(value, ast.expr):
            return self.resolve(value, depth + 1)
        return self._canonical(value, depth + 1) if value else None

    def string(self, node: ast.expr, depth: int = 0) -> str:
        if not depth:
            self.expansions = 0
        self.expansions += 1
        if self.expansions > 1024:
            raise ValueError("Value expansion limit exceeded")
        if depth > 32:
            raise ValueError("Value resolution depth exceeded")
        value = self.resolve(node)
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return value.value
        if isinstance(value, ast.JoinedStr):
            if all(isinstance(part, ast.Constant) for part in value.values):
                return "".join(
                    str(part.value)
                    for part in value.values
                    if isinstance(part, ast.Constant)
                )
            raise ValueError("Formatting before translation")
        if isinstance(value, ast.BinOp) and isinstance(value.op, ast.Add):
            left = self.string(value.left, depth + 1)
            right = self.string(value.right, depth + 1)
            if max(len(left), len(right)) > 500000:
                raise ValueError("Expansion limit exceeded")
            return left + right
        if (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Attribute)
            and value.func.attr == "format"
        ) or (isinstance(value, ast.BinOp) and isinstance(value.op, ast.Mod)):
            raise ValueError("Formatting before translation")
        raise ValueError(f"Cannot resolve {ast.unparse(node)}")

    def _canonical(self, name: str, depth: int) -> str | ast.expr | None:
        module, _, member = name.rpartition(".")
        if module not in self.modules:
            return name
        value = self.modules[module].lookup(member)
        if isinstance(value, ast.expr):
            return self.resolve(value, depth + 1)
        if value and value not in (name, member):
            if depth > 32:
                raise ValueError("Cyclic import")
            return self._canonical(value, depth + 1)
        return name if value else None
