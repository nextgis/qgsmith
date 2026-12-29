# SPDX-License-Identifier: GPL-2.0-or-later

import re
from collections.abc import Sequence

import typer
from rich.console import Console, Group
from rich.live import Live
from rich.text import Text

from qgsmith.features.qgis.models import QgisCommand, QgisEnvironment

from .runtime import Output

_KEYS = re.compile(r"\x1b(?:\[|O)[AB]|[\x00\xe0][HP]|.", re.DOTALL)
_UP = {"\x1b[A", "\x1bOA", "\x00H", "\xe0H"}
_DOWN = {"\x1b[B", "\x1bOB", "\x00P", "\xe0P"}


def choose(
    output: Output,
    title: str,
    labels: Sequence[str],
    *,
    current: int | None = None,
    default: int | None = None,
) -> int:
    """Return the confirmed row; Ctrl+C or EOF aborts before any write.

    Call only after checking that stdin and stderr can be interactive.
    The saved row and the initial cursor are independent.
    """
    if not output.can_animate(stderr=True):
        return _numbered_choice(title, labels, current, default)
    console = output.console(stderr=True)
    cursor = default if default is not None else 0
    try:
        with Live(
            console=console,
            auto_refresh=False,
            transient=True,
            vertical_overflow="visible",
            redirect_stdout=False,
            redirect_stderr=False,
        ) as menu:
            while True:
                menu.update(
                    _menu(console, title, labels, cursor, current, default),
                    refresh=True,
                )
                keys = typer.getchar()
                if not keys:
                    raise EOFError
                cursor, confirmed = _move(keys, cursor, len(labels))
                if confirmed:
                    return cursor
    except (KeyboardInterrupt, EOFError) as error:
        raise typer.Abort() from error


def _move(keys: str, cursor: int, count: int) -> tuple[int, bool]:
    for key in _KEYS.findall(keys):
        if key in ("\x03", "\x04", "\x1a"):
            raise typer.Abort()
        if key in _UP:
            cursor = max(0, cursor - 1)
        elif key in _DOWN:
            cursor = min(count - 1, cursor + 1)
        elif key in ("\n", "\r"):
            return cursor, True
    return cursor, False


def _label(
    label: str, index: int, current: int | None, default: int | None
) -> str:
    if index == current:
        return f"{label} (current)"
    if index == default:
        return f"{label} (default)"
    return label


def _menu(
    console: Console,
    title: str,
    labels: Sequence[str],
    cursor: int,
    current: int | None,
    default: int | None,
) -> Group:
    header = Text(title, style="bold", overflow="fold")
    footer = Text(
        "Up/Down: move   Enter: select   Ctrl+C: cancel", overflow="fold"
    )
    rows = [
        Text(
            ("  > " if index == cursor else "    ")
            + _label(label, index, current, default),
            style="bold cyan" if index == cursor else "",
            overflow="fold",
        )
        for index, label in enumerate(labels)
    ]
    width = console.width
    budget = (
        console.height
        - sum(len(text.wrap(console, width)) for text in (header, footer))
        - 2
    )
    sizes = [len(row.wrap(console, width)) for row in rows]
    start = end = cursor
    budget -= sizes[cursor]
    while start and budget >= sizes[start - 1]:
        start -= 1
        budget -= sizes[start]
    while end + 1 < len(rows) and budget >= sizes[end + 1]:
        end += 1
        budget -= sizes[end]
    position = Text(
        f"{cursor + 1}/{len(rows)}" if len(rows) > end - start + 1 else ""
    )
    return Group(header, *rows[start : end + 1], position, footer)


def _numbered_choice(
    title: str,
    labels: Sequence[str],
    current: int | None,
    default: int | None,
) -> int:
    typer.echo(title, err=True)
    for index, label in enumerate(labels):
        typer.echo(
            f"  {index + 1}: {_label(label, index, current, default)}",
            err=True,
        )
    typer.echo("Ctrl+C: cancel", err=True)
    number = typer.prompt(
        "Number",
        type=int,
        err=True,
        default=None if default is None else default + 1,
    )
    if not 1 <= number <= len(labels):
        raise typer.BadParameter("Choose one of the listed numbers")
    return number - 1


def choose_environment(
    output: Output,
    project: str,
    saved: QgisCommand | None,
    environments: tuple[QgisEnvironment, ...],
) -> QgisEnvironment:
    """Present the runtime choices shared by project and editor setup."""
    labels = [
        f"{item.version}  {' '.join(item.command.invocation())}"
        for item in environments
    ]
    title = f"Select a QGIS installation for {project}"
    if saved is not None:
        title += f"\nSaved QGIS: {' '.join(saved.invocation())}"
    index = choose(output, title, labels)
    return environments[index]
