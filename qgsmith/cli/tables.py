# SPDX-License-Identifier: GPL-2.0-or-later

from collections.abc import Sequence
from dataclasses import dataclass

from rich.console import Console
from rich.table import Table
from rich.text import Text


@dataclass(frozen=True)
class Column:
    label: str
    numeric: bool = False


def print_rows(
    console: Console,
    columns: Sequence[Column],
    rows: Sequence[Sequence[str]],
) -> None:
    """Use a comparison table when it fits, otherwise show labeled records."""
    cells = [[Text(value, overflow="fold") for value in row] for row in rows]
    headers = [Text(column.label) for column in columns]
    widths = [
        max(cell.cell_len for cell in col)
        for col in zip(headers, *cells, strict=True)
    ]
    if sum(widths) + 2 * (len(columns) - 1) <= console.width:
        table = Table.grid(padding=(0, 2))
        for column, width in zip(columns, widths, strict=True):
            table.add_column(
                width=width, justify="right" if column.numeric else "left"
            )
        table.add_row(
            *(Text(header.plain, style="bold") for header in headers)
        )
        for row in cells:
            table.add_row(*row)
        console.print(table)
        return
    for index, row in enumerate(cells):
        if index:
            console.print()
        _print_record(console, columns, row)


def _print_record(
    console: Console, columns: Sequence[Column], row: list[Text]
) -> None:
    for column, value in zip(columns, row, strict=True):
        label = Text(f"{column.label}: ", style="bold")
        if label.cell_len + value.cell_len <= console.width:
            console.print(label.append(value))
        else:
            label.rstrip()
            console.print(label)
            console.print(Text("  ").append(value), overflow="fold")
