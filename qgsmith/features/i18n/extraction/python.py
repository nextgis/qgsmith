# SPDX-License-Identifier: GPL-2.0-or-later

import ast
import json
import re
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
from string import Formatter

from .._contract import RESERVED
from ..model import Analysis, Location, Message
from .symbols import Index

ID_MARKERS = {"qtTrId", "QT_TRID_NOOP", "QT_TRID_N_NOOP"}
MARKERS = ID_MARKERS | {
    "QT_TR_NOOP",
    "QT_TR_N_NOOP",
    "QT_TRANSLATE_NOOP",
    "QT_TRANSLATE_N_NOOP",
    "QT_TRANSLATE_NOOP3",
    "QT_TRANSLATE_N_NOOP3",
}

_QT = ("PyQt5.", "PyQt6.", "qgis.PyQt.", "qgis.core.", "qgis.gui.")
_APPLICATIONS = ("QCoreApplication", "QApplication", "QgsApplication")
_QT_RECEIVERS = set(
    """QObject QThread QTimer QCoreApplication QApplication
QGuiApplication QEventLoop QAbstractItemModel QAbstractListModel
QAbstractTableModel QSortFilterProxyModel QStandardItemModel QSettings
QNetworkAccessManager QAction QShortcut QWidget QDialog QMainWindow
QDockWidget QWizard QWizardPage QGroupBox QLineEdit QTextEdit QLabel
QPlainTextEdit QMenu QMenuBar QToolBar QPushButton QAbstractButton
QToolButton QRadioButton QCheckBox QComboBox QSpinBox QDoubleSpinBox
QSlider QTreeView QTreeWidget QListView QListWidget QTableView QTableWidget
QAbstractItemView QStyledItemDelegate QItemDelegate QTabWidget QFrame
QProgressDialog QMessageBox QFileDialog QDialogButtonBox QScrollArea
QgsApplication QgsTask QgsDockWidget QgsExtentWidget QgsMapLayerConfigWidget
QgsOptionsPageWidget QgsMapTool QgsMapCanvas QgsProcessingAlgorithmDialogBase
QgsMapLayer QgsVectorLayer QgsRasterLayer QgsProject QgsMessageBar
QgsMapLayerComboBox QgsPanelWidget QgsFilterLineEdit QgsFileWidget""".split()
)


@dataclass(frozen=True)
class Contract:
    """Map a translation call to argument roles and wrapper defaults."""

    context: str | int
    source: int
    comment: int | None = None
    count: int | None = None
    # None denotes a configured rule with no explicit numerus assertion.
    plural: bool | None = False
    by_id: bool = False
    parameters: tuple[str, ...] = ()
    fixed_comment: str | None = None
    defaults: tuple[tuple[int, ast.expr], ...] = ()
    formatting: bool = False
    numerus_assertion: bool | None = None

    def arguments(self, call: ast.Call) -> dict[int, ast.expr]:
        args = dict(enumerate(call.args))
        aliases = {
            "sourceText": "source",
            "text": "source",
            "comment": "disambiguation",
        }
        for keyword in call.keywords:
            name = keyword.arg or ""
            if self.formatting and name not in RESERVED:
                continue
            if not self.formatting and name not in self.parameters:
                name = aliases.get(name, name)
            params = self.parameters
            if name not in params or params.index(name) in args:
                raise ValueError(f"Invalid translation argument: {name}")
            args[self.parameters.index(name)] = keyword.value
        if self.parameters and len(args) > len(self.parameters):
            raise ValueError("Too many arguments")
        for position, value in self.defaults:
            args.setdefault(position, value)
        if (
            self.source not in args
            or isinstance(self.context, int)
            and self.context not in args
        ):
            raise ValueError("Missing translation argument")
        return args

    def is_plural(self, args: dict[int, ast.expr]) -> bool:
        """Resolve the actual call, including a forwarded or default count."""
        return bool(self.plural) or (
            self.count in args and has_count(args[self.count])
        )

    def assert_numerus(
        self, expected: bool | None, inherited: bool | None
    ) -> "Contract":
        """Check fixed numerus and carry assertions for a forwarded count."""
        assertions = {
            value for value in (expected, inherited) if value is not None
        }
        if self.count is None or self.plural:
            assertions.add(bool(self.plural))
        if len(assertions) > 1:
            raise ValueError("numerus")
        if self.count is not None and not self.plural and assertions:
            return replace(self, numerus_assertion=assertions.pop())
        return self


_OBJECT_TR = Contract(
    0,
    1,
    2,
    3,
    parameters=("obj", "source", "disambiguation", "n"),
    formatting=True,
)

_EXPLICIT_TR = Contract(
    0,
    1,
    2,
    3,
    parameters=("context", "source", "disambiguation", "n"),
    formatting=True,
)


class Analyzer:
    """Resolve contracts and extract calls from a complete module index."""

    def __init__(
        self, index: Index, result: Analysis, rules: dict[str, Contract]
    ) -> None:
        self.index = index
        self.result = result
        self.rules = rules
        self.inferred: dict[str, Contract] = {}
        self.forwarded: set[ast.Call] = set()
        self.bases: dict[str, list[str]] = {}
        self.ambiguous: dict[str, Location] = {}
        self.translations: dict[ast.Call, list[Contract]] = {}
        self.lineages: dict[str, list[str]] = {}
        self.formats: list[_FormatCall] = []

    def run(self) -> None:
        for name, node in self.index.classes.items():
            try:
                self.bases[name] = self._base_names(node)
            except ValueError as error:
                self._problem(node, error)
        for name, node in self.index.functions.items():
            try:
                self._wrapper(name, ())
            except ValueError as error:
                self._problem(node, error)
        for call in sorted(
            self.index.calls,
            key=lambda c: (
                self.index.locations[c].path,
                c.lineno,
                c.col_offset,
            ),
        ):
            if call in self.forwarded:
                continue
            try:
                contracts = self._contracts(call)
                if contracts:
                    self.translations[call] = contracts
            except ValueError as error:
                self._problem(call, error)
        counts = Counter(
            (self.index.locations[c].path, c.lineno) for c in self.translations
        )
        for call, contracts in self.translations.items():
            location = self.index.locations[call]
            try:
                notes = self._notes(
                    location, counts[location.path, call.lineno] > 1
                )
                for contract in contracts:
                    self._extract(call, contract, notes)
            except ValueError as error:
                self._problem(call, error)

        for formatted in self.formats:
            formatted.check(self.result)

    def _ancestors(self, name: str, seen: tuple[str, ...] = ()) -> list[str]:
        if name in seen or len(seen) > 32:
            raise ValueError("Cyclic or too deep inheritance")
        if name in self.lineages:
            return self.lineages[name]
        bases = self.bases.get(name, [])
        if len(bases) >= 128:
            raise ValueError("Inheritance expansion limit exceeded")
        pending = [self._ancestors(base, (*seen, name))[:] for base in bases]
        if bases:
            pending.append(bases[:])
        names = [name]
        while pending:
            head = self._c3_head(name, pending)
            names.append(head)
            if len(names) > 128:
                raise ValueError("Inheritance expansion limit exceeded")
            for order in pending:
                if order[0] == head:
                    order.pop(0)
            pending = [order for order in pending if order]
        self.lineages[name] = names
        return names

    @staticmethod
    def _c3_head(name: str, pending: list[list[str]]) -> str:
        tails = {base for order in pending for base in order[1:]}
        for order in pending:
            if order[0] not in tails:
                return order[0]
        raise ValueError(f"Inconsistent method resolution order: {name}")

    def _qt_class(self, name: str) -> bool:
        return any(
            base.startswith(_QT) and base.rsplit(".", 1)[-1] in _QT_RECEIVERS
            for base in self._ancestors(name)
        )

    def _base_names(self, node: ast.ClassDef) -> list[str]:
        bases = []
        for expr in node.bases:
            target = expr.value if isinstance(expr, ast.Subscript) else expr
            base = self.index.resolve(target)
            if isinstance(base, str):
                bases.append(base)
        return bases

    def _problem(
        self, node: ast.AST, error: ValueError, *, hint: str = ""
    ) -> None:
        reason = str(error)
        code = "I18N003"
        fix = "Use a single static string or define a translation rule."
        if reason.startswith("Formatting"):
            code = "I18N001"
            fix = 'Format afterwards: tr("File {name}").format(name=name).'
        elif "argument" in reason or "conflict" in reason:
            code = "I18N004"
        self.result.issue(
            code, self.index.locations[node], reason, hint or fix
        )

    def _mark_id_forwarding(self, node: ast.FunctionDef) -> None:
        # A Python qtTrId implementation can delegate to Qt's empty context.
        parameters = node.args.posonlyargs + node.args.args
        if not parameters or node.name != "qtTrId":
            return
        for statement in node.body:
            if isinstance(statement, ast.Return) and isinstance(
                statement.value, ast.Call
            ):
                call = statement.value
                if self._forwards_id(call, parameters[0].arg):
                    self.forwarded.add(call)

    def _forwards_id(self, call: ast.Call, parameter: str) -> bool:
        target = self.index.resolve(call.func)
        if not isinstance(target, str) or not (inner := builtin(target, "")):
            return False
        args = inner.arguments(call)
        source = args[inner.source]
        if not isinstance(source, ast.Name) or source.id != parameter:
            return False
        if inner.by_id:
            return True
        if not isinstance(inner.context, int):
            return False
        context = args[inner.context]
        return isinstance(context, ast.Constant) and context.value == ""

    def _wrapper(self, name: str, stack: tuple[str, ...]) -> Contract | None:
        if name in self.inferred:
            return self.inferred[name]
        node = self.index.functions.get(name)
        if not node:
            return self.rules.get(name)
        symbol = name.rsplit(".", 1)[-1]
        if symbol in MARKERS and not self.index.scopes[node].owner:
            contract = self.rules.get(name) or builtin(symbol, "")
            if contract:
                self.inferred[name] = contract
                if contract.by_id:
                    self._mark_id_forwarding(node)
                    return contract
                # Preserve marker semantics while marking forwarded calls.
                self._infer_wrapper(name, stack, node)
                self.inferred[name] = contract
                return contract
        return self._infer_wrapper(name, stack, node)

    def _infer_wrapper(
        self, name: str, stack: tuple[str, ...], node: ast.FunctionDef
    ) -> Contract | None:
        body = [
            s
            for s in node.body
            if not (
                isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant)
            )
        ]
        if (
            len(body) != 1
            or not isinstance(body[0], ast.Return)
            or not isinstance(body[0].value, ast.Call)
        ):
            return self.rules.get(name)
        call = body[0].value
        args = [
            a.arg
            for a in (
                *node.args.posonlyargs,
                *node.args.args,
                *node.args.kwonlyargs,
            )
            if a.arg not in ("self", "cls")
        ]
        if not any(
            isinstance(v, ast.Name) and v.id in args
            for v in [*call.args, *(k.value for k in call.keywords)]
        ):
            return self.rules.get(name)
        target = self.index.resolve(call.func)
        if not isinstance(target, str):
            return self.rules.get(name)
        if name in stack or len(stack) > 32:
            raise ValueError(f"Cyclic wrapper: {name}")
        inner = (
            self._runtime_contract(target, "")
            or builtin(target, "")
            or self._wrapper(target, (*stack, name))
        )
        if not inner:
            return self.rules.get(name)
        values = inner.arguments(call)
        positions = {
            i: args.index(v.id)
            for i, v in values.items()
            if isinstance(v, ast.Name) and v.id in args
        }
        if inner.source not in positions:
            return self.rules.get(name)
        self.forwarded.add(call)
        context = inner.context
        if isinstance(context, int):
            if context in positions:
                context = positions[context]
            else:
                try:
                    context = self.index.string(values[context])
                except ValueError:
                    if name in self.rules:
                        return self.rules[name]
                    self.ambiguous[name] = self.index.locations[node]
                    self._uncertain(call, name)
                    return None
        comment = (
            positions.get(inner.comment) if inner.comment is not None else None
        )
        count = positions.get(inner.count) if inner.count is not None else None
        fixed_comment = inner.fixed_comment
        if inner.comment in values and comment is None:
            value = values[inner.comment]
            if not (isinstance(value, ast.Constant) and value.value is None):
                fixed_comment = self.index.string(value)
        inferred = Contract(
            context,
            positions[inner.source],
            comment,
            count,
            inner.plural
            or (
                inner.count in values
                and count is None
                and has_count(values[inner.count])
            ),
            inner.by_id,
            tuple(args),
            fixed_comment,
            wrapper_defaults(node.args, args),
        )
        rule = self.rules.get(name)
        if rule and (
            (rule.context, rule.source, rule.by_id)
            != (inferred.context, inferred.source, inferred.by_id)
            or (rule.comment is not None and rule.comment != inferred.comment)
            or (rule.count is not None and rule.count != inferred.count)
        ):
            self.ambiguous[name] = self.index.locations[node]
            raise ValueError(f"Rule conflict with {name}")
        try:
            inferred = inferred.assert_numerus(
                rule.plural if rule else None, inner.numerus_assertion
            )
        except ValueError as error:
            self.ambiguous[name] = self.index.locations[node]
            raise ValueError(f"Rule conflict with {name}: numerus") from error
        self.inferred[name] = inferred
        return inferred

    def _uncertain(self, call: ast.Call, name: str) -> None:
        related = (self.ambiguous[name],) if name in self.ambiguous else ()
        self.result.issue(
            "I18N002",
            self.index.locations[call],
            f"Unresolved receiver or context: {name}",
            "Specify a qualified function rule.",
            related=related,
        )

    def _runtime_contract(self, name: str, owner: str) -> Contract | None:
        module, _, method = name.rpartition(".")
        if module not in self.index.runtime_modules:
            return None
        if method == "qtTranslate":
            return _EXPLICIT_TR
        if method == "qtTrId":
            return Contract(
                owner,
                0,
                count=1,
                by_id=True,
                parameters=("id", "n"),
                formatting=True,
            )
        return None

    def _contracts(self, call: ast.Call) -> list[Contract]:
        owner = self.index.scopes[call].owner
        func = call.func
        name = self.index.resolve(func)
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "tr"
            and isinstance(func.value, ast.Call)
            and ast.unparse(func.value.func) == "super"
        ):
            name = owner + ".tr"
        if not isinstance(name, str):
            if isinstance(func, ast.Attribute) and func.attr == "tr":
                self._uncertain(call, ast.unparse(func))
            elif isinstance(func, ast.Attribute) and func.attr == "translate":
                return self._ambiguous_translate(call, func)
            elif isinstance(func, ast.Name) and self._rebound(func):
                self._uncertain(call, func.id)
            return []
        receiver, _, method = name.rpartition(".")
        if runtime := self._runtime_contract(name, owner.split(".")[-1]):
            return [runtime]
        if method == "qtTr" and receiver in self.index.runtime_modules:
            return self._object_contracts(call)
        if method == "tr" and receiver in self.bases:
            return self._tr_contracts(call, receiver)
        for base in self._ancestors(receiver):
            member = f"{base}.{method}" if base else method
            if member in self.ambiguous:
                self._uncertain(call, member)
                return []
            contract = self.inferred.get(member) or self.rules.get(member)
            if contract:
                return [contract]
            if member in self.index.functions:
                return []
        if contract := builtin(name, owner.split(".")[-1]):
            if contract.by_id and name.startswith(("PyQt6.", "qgis.PyQt.")):
                self.result.issue(
                    "I18N008",
                    self.index.locations[call],
                    f"ID API may be unavailable: {name}",
                    "Verify the binding or configure an ID wrapper.",
                    warning=True,
                )
            return [contract]
        if method in ("tr", "_translate"):
            self._uncertain(call, name)
        return []

    def _ambiguous_translate(
        self, call: ast.Call, func: ast.Attribute
    ) -> list[Contract]:
        """Accept alternative imports only when all bind the same Qt API."""
        root = func.value
        suffix = ".translate"
        while isinstance(root, ast.Attribute):
            suffix = f".{root.attr}{suffix}"
            root = root.value
        if not isinstance(root, ast.Name):
            return []
        name = root.id
        scope = self.index.scopes[root].defining_scope(name)
        if scope is None:
            return []

        candidates = scope.ambiguous.get(name, [])
        contracts = [
            builtin(f"{target}{suffix}", scope.owner)
            for target in candidates
            if isinstance(target, str)
        ]
        if not any(contracts):
            return []
        if len(contracts) != len(candidates) or not all(contracts):
            self._uncertain(call, ast.unparse(func))
            return []
        return [contract for contract in contracts[:1] if contract]

    def _rebound(self, func: ast.Name) -> bool:
        scope = self.index.scopes[func].defining_scope(func.id)
        if scope is None:
            return False
        targets = (
            self.index.resolve(v) if isinstance(v, ast.expr) else v
            for v in scope.ambiguous.get(func.id, [])
        )
        for target in targets:
            if isinstance(target, str) and (
                self._runtime_contract(target, scope.owner)
                or builtin(target, scope.owner)
                or target in self.inferred
                or target in self.rules
                or target.endswith((".tr", ".qtTr"))
            ):
                return True
        return False

    def _object_contracts(self, call: ast.Call) -> list[Contract]:
        obj = _OBJECT_TR.arguments(call)[0]
        if (
            isinstance(obj, ast.Attribute)
            and isinstance(obj.value, ast.Name)
            and obj.value.id == "self"
        ):
            owner = self.index.scopes[obj].owner
            field = self.index.instance_fields.get((owner, obj.attr))
            if field is not None:
                obj = field

        value = self.index.resolve(obj)
        receiver = self._object_receiver(obj, value)
        if (
            not isinstance(receiver, str)
            or receiver not in self.bases
            or not self._qt_class(receiver)
        ):
            self._uncertain(call, ast.unparse(obj))
            return []

        contracts = self._receiver_contracts(
            call,
            receiver,
            polymorphic=not isinstance(value, ast.Call),
            object_call=True,
        )
        result = []
        for contract in contracts:
            if (
                (contract.source, contract.comment, contract.count)
                != (0, 1, 2)
                or not isinstance(contract.context, str)
                or contract.by_id
            ):
                self._uncertain(call, receiver + ".tr")
                return []
            result.append(replace(_OBJECT_TR, context=contract.context))
        return result

    def _object_receiver(
        self, obj: ast.expr, value: str | ast.expr | None
    ) -> str | ast.expr | None:
        if isinstance(value, ast.Call):
            return self.index.resolve(value.func)
        if not isinstance(obj, ast.Name):
            return None
        if obj.id == "self":
            return value

        scope = self.index.scopes[obj].defining_scope(obj.id)
        if not scope or obj.id in scope.ambiguous:
            return None
        annotation = scope.annotations.get(obj.id)
        return self.index.resolve(annotation) if annotation else None

    def _tr_contracts(self, call: ast.Call, receiver: str) -> list[Contract]:
        func = call.func
        target = (
            ast.unparse(func.value)
            if isinstance(func, ast.Attribute)
            else "self"
        )
        return self._receiver_contracts(
            call,
            receiver,
            polymorphic=target in ("self", "cls", "super()"),
            via_super=target == "super()",
        )

    def _receiver_contracts(
        self,
        call: ast.Call,
        receiver: str,
        *,
        polymorphic: bool,
        via_super: bool = False,
        object_call: bool = False,
    ) -> list[Contract]:
        candidates = [receiver]
        if polymorphic:
            candidates = [
                c for c in self.bases if receiver in self._ancestors(c)
            ]
        elif (
            not object_call
            and self._qt_class(receiver)
            and not any(
                base.startswith("PyQt6.") for base in self._ancestors(receiver)
            )
        ):
            self.result.issue(
                "I18N002",
                self.index.locations[call],
                f"{receiver}.tr requires an instance on PyQt5",
                "Use an explicit QCoreApplication.translate context.",
            )
        contracts = []
        for candidate in candidates:
            start = receiver if via_super else ""
            contract = self._receiver_contract(call, candidate, start)
            if not contract and object_call:
                self._uncertain(call, candidate + ".tr")
            if contract and contract not in contracts:
                contracts.append(contract)
        contexts = sorted({str(c.context) for c in contracts})
        if len(contexts) > 1:
            self.result.issue(
                "I18N002",
                self.index.locations[call],
                f"{receiver} receivers: {contexts}",
                "Verify subclasses outside this project.",
                warning=True,
                related=tuple(
                    self.index.locations[self.index.classes[c]]
                    for c in candidates
                ),
            )
        return contracts

    def _receiver_contract(
        self, call: ast.Call, candidate: str, start: str
    ) -> Contract | None:
        bases = self._ancestors(candidate)
        if start:
            bases = bases[bases.index(start) + 1 :]
        for base in bases:
            member = base + ".tr"
            if member in self.ambiguous:
                self._uncertain(call, member)
                return None
            if contract := self.inferred.get(member) or self.rules.get(member):
                return contract
            if member in self.index.functions:
                return None
        if not self._qt_class(candidate):
            if not any(
                candidate in self._ancestors(c) and self._qt_class(c)
                for c in self.bases
            ):
                self._uncertain(call, candidate + ".tr")
            return None
        return Contract(
            candidate.split(".")[-1],
            0,
            1,
            2,
            parameters=("source", "disambiguation", "n"),
        )

    def _notes(self, location: Location, ambiguous: bool) -> list[str]:
        notes = []
        line = (location.line or 0) - 1
        while note := self.index.comments.get((location.path, line)):
            notes.append(note)
            line -= 1
        if notes and ambiguous:
            self.result.issue(
                "I18N002",
                location,
                "Ambiguous annotation",
                "Put each call on its own line.",
            )
            return []
        return notes[::-1]

    def _marked_table(self, lookup: ast.Subscript, context: str) -> bool:
        # Markers own the catalog entries. Only check the declaration here.
        table = self.index.resolve(lookup.value)
        if (
            not isinstance(table, ast.Dict)
            or not table.values
            or None in table.keys
        ):
            return False
        if (
            self.index.locations[table].path
            != self.index.locations[lookup].path
        ):
            return False
        return all(
            self._marker_context(value) == context for value in table.values
        )

    def _marker_context(self, value: ast.expr) -> str | None:
        if not isinstance(value, ast.Call) or value not in self.translations:
            return None
        name = self.index.resolve(value.func)
        if (
            not isinstance(name, str)
            or name.split(".")[-1] != "QT_TRANSLATE_NOOP"
        ):
            return None
        marker = builtin(name, "")
        if not marker or self.translations[value] != [marker]:
            return None
        return self.index.string(marker.arguments(value)[0])

    def _id_expression(self, expression: ast.expr) -> ast.expr:
        marker = self.index.resolve(expression)
        if not isinstance(marker, ast.Call):
            return expression
        target = self.index.resolve(marker.func)
        definitions = self.translations.get(marker, [])
        if not isinstance(target, str) or len(definitions) != 1:
            return expression
        definition = definitions[0]
        if definition.by_id and target.rsplit(".", 1)[-1] in (
            "QT_TRID_NOOP",
            "QT_TRID_N_NOOP",
        ):
            return definition.arguments(marker)[definition.source]
        return expression

    def _label(self, call: ast.Call, notes: list[str]) -> str | None:
        labels = {note[2:].strip() for note in notes if note.startswith("#@")}
        if not labels:
            return None
        if len(labels) != 1 or "" in labels:
            raise ValueError("Expected one non-empty #@ label")
        label = labels.pop()
        for token in re.findall(r"<(\w+)>", label):
            if token not in {"class", "context", "file", "module", "package"}:
                self.result.issue(
                    "I18N014",
                    self.index.locations[call],
                    f"Unknown label placeholder <{token}>",
                    "Check the placeholder spelling.",
                    warning=True,
                )
        location = self.index.locations[call]
        scope = self.index.scopes[call]
        owner = scope.owner
        while scope.parent:
            scope = scope.parent
        file = Path(location.path).name
        package = (
            scope.name
            if file == "__init__.py"
            else scope.name.rpartition(".")[0]
        )
        if "<package>" in label and not package:
            self.result.issue(
                "I18N014",
                location,
                "No package available; using <unnamed>",
                "Use <module> for standalone modules.",
                warning=True,
            )
        if "<class>" in label and not owner:
            self.result.issue(
                "I18N014",
                location,
                "No class available for <class>; using <unnamed>",
                "Use <file> or <context> outside classes.",
                warning=True,
            )
        return (
            label.replace("<class>", owner.rsplit(".", 1)[-1] or "<unnamed>")
            .replace("<context>", owner or scope.name)
            .replace("<file>", file)
            .replace("<module>", scope.name)
            .replace("<package>", package or "<unnamed>")
        )

    def _extract(
        self, call: ast.Call, contract: Contract, notes: list[str]
    ) -> None:
        args = contract.arguments(call)
        try:
            context = (
                self.index.string(args[contract.context])
                if isinstance(contract.context, int)
                else contract.context
            )
        except ValueError as error:
            self._uncertain(call, str(error))
            return
        if not contract.by_id and not context:
            self._uncertain(call, repr([context]))
            return
        comment = contract.fixed_comment or ""
        if contract.comment in args:
            value = args[contract.comment]
            if not (isinstance(value, ast.Constant) and value.value is None):
                comment = self.index.string(value)
        plural = contract.is_plural(args)
        expected = contract.numerus_assertion
        if expected is not None and plural != expected:
            raise ValueError("Rule conflict with inferred call: numerus")
        expression = args[contract.source]
        if contract.by_id:
            expression = self._id_expression(expression)
        if isinstance(expression, ast.Subscript) and not contract.by_id:
            if (
                not comment
                and not plural
                and self._marked_table(expression, context)
            ):
                return
            self._problem(
                call,
                ValueError(f"Cannot resolve {ast.unparse(expression)}"),
                hint="Mark each table value with QT_TRANSLATE_NOOP using "
                "the same context, or translate a literal directly.",
            )
            return
        try:
            source = self.index.string(expression)
        except ValueError as error:
            hint = "" if contract.by_id else template_hint(expression)
            self._problem(call, error, hint=hint)
            return
        original = ""
        for note in notes:
            if note.startswith("#%"):
                literal = note[2:].strip()
                if literal.startswith(('"', "'")):
                    try:
                        literal = ast.literal_eval(literal)
                    except (SyntaxError, ValueError) as error:
                        raise ValueError("Invalid #% source") from error
                if not isinstance(literal, str):
                    raise ValueError("Expected a string after #%")
                original += literal
        location = self.index.locations[call]
        hints = [n[2:].strip() for n in notes if n.startswith("#:")]
        annotations = [n for n in notes if n.startswith(("#=", "#~"))]
        message = Message(
            context,
            original or None if contract.by_id else source,
            comment or None,
            plural,
            source if contract.by_id else None,
        )
        message.extra_comments = hints
        message.label = self._label(call, notes)
        message.annotations = annotations
        self.result.add(message, location)
        if contract.formatting:
            names = {
                kw.arg
                for kw in call.keywords
                if kw.arg and kw.arg not in RESERVED
            }
            dynamic = any(kw.arg is None for kw in call.keywords)
            if names or dynamic:
                self.formats.append(
                    _FormatCall(message, location, names, dynamic)
                )
        parent = self.index.parents[call]
        if isinstance(parent, ast.BinOp) and isinstance(parent.op, ast.Add):
            self.result.issue(
                "I18N009",
                location,
                "Concatenation after translation",
                "Translate one complete template.",
                warning=True,
            )


def format_names(template: str, depth: int = 0) -> set[str]:
    names = set()
    for _, field, spec, conversion in Formatter().parse(template):
        if field is None:
            continue
        if depth > 1 or conversion not in (None, "r", "s", "a"):
            raise ValueError(f"Invalid format field: {field}")
        name = re.split(r"[.\[]", field, maxsplit=1)[0]
        if not name or name.isdecimal() or name in RESERVED:
            raise ValueError(f"Invalid or reserved format field: {field!r}")
        names.add(name)
        if spec:
            names.update(format_names(spec, depth + 1))
    return names


def wrapper_defaults(
    signature: ast.arguments, names: list[str]
) -> tuple[tuple[int, ast.expr], ...]:
    positional = signature.posonlyargs + signature.args
    start = len(positional) - len(signature.defaults)
    pairs = zip(
        positional[start:] + signature.kwonlyargs,
        [*signature.defaults, *signature.kw_defaults],
        strict=True,
    )
    return tuple(
        (names.index(arg.arg), value)
        for arg, value in pairs
        if value is not None and arg.arg in names
    )


def has_count(value: ast.expr) -> bool:
    return not (
        isinstance(value, ast.UnaryOp)
        and isinstance(value.op, ast.USub)
        and isinstance(value.operand, ast.Constant)
        and value.operand.value == 1
    )


def template_hint(expression: ast.expr) -> str:
    if isinstance(expression, ast.JoinedStr) and len(expression.values) == 2:
        prefix, field = expression.values
        if (
            not isinstance(field, ast.FormattedValue)
            or field.format_spec
            or field.conversion != -1
        ):
            return ""
        variable = field.value
    elif isinstance(expression, ast.BinOp) and isinstance(
        expression.op, ast.Add
    ):
        prefix, variable = expression.left, expression.right
    else:
        return ""
    if not isinstance(prefix, ast.Constant) or not isinstance(
        prefix.value, str
    ):
        return ""
    if not isinstance(variable, ast.Name) or variable.id == "self":
        return ""
    name = variable.id
    text = (
        prefix.value.replace("{", "{{").replace("}", "}}") + "{" + name + "}"
    )
    literal = json.dumps(text, ensure_ascii=False)
    return f"Format afterwards: tr({literal}).format({name}={name})."


def builtin(name: str, owner: str) -> Contract | None:
    prefix, _, symbol = name.rpartition(".")
    if (
        symbol not in MARKERS
        and prefix
        and not name.startswith(_QT)
        and prefix not in _APPLICATIONS
    ):
        return None
    if symbol == "translate" and prefix.split(".")[-1] in _APPLICATIONS:
        return Contract(
            0, 1, 2, 3, parameters=("context", "source", "disambiguation", "n")
        )
    if symbol not in MARKERS:
        return None
    plural = "_N_" in symbol
    if symbol in ID_MARKERS:
        count = 1 if symbol == "qtTrId" else None
        return Contract(
            owner,
            0,
            count=count,
            plural=plural,
            by_id=True,
            parameters=("id", "n") if count else ("id",),
        )
    if "TRANSLATE" in symbol:
        third = symbol.endswith("3")
        return Contract(
            0,
            1,
            2 if third else None,
            plural=plural,
            parameters=("context", "source", "disambiguation")[
                : 3 if third else 2
            ],
        )
    return Contract(owner, 0, plural=plural, parameters=("source",))


@dataclass(frozen=True)
class _FormatCall:
    """Defer keyword checks until all definitions of an ID are available."""

    message: Message
    location: Location
    names: set[str]
    dynamic: bool

    def check(self, result: Analysis) -> None:
        current = result.for_domain(self.message.domain).get(self.message.key)
        if not current or not current.source:
            return
        try:
            required = format_names(current.source)
        except ValueError as exc:
            result.issue(
                "I18N015",
                self.location,
                str(exc),
                "Use named Python fields and %n or %Ln for counts.",
            )
            return
        if not self.dynamic and (missing := required - self.names):
            result.issue(
                "I18N015",
                self.location,
                f"Missing format arguments: {sorted(missing)}",
                "Supply the missing keyword arguments.",
            )
        if extra := self.names - required:
            result.issue(
                "I18N015",
                self.location,
                f"Unused format arguments: {sorted(extra)}",
                "Check the field names.",
                warning=True,
            )
