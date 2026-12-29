# SPDX-License-Identifier: GPL-2.0-or-later

import logging
import os
import sys
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from textwrap import fill
from typing import NoReturn

import typer
from typer.core import TyperArgument, TyperCommand, TyperGroup

from qgsmith.features.build.output import BuildCommitError, CleanBuildError
from qgsmith.infrastructure.filesystem.atomic import CommitError

from .logging_path import validate_log_path
from .runtime import (
    EXPECTED,
    Color,
    Level,
    OperationError,
    Output,
    PartialFailure,
    message,
    unexpected,
)

_OPERATION_ERRORS = (OperationError, *EXPECTED)
_OPTION_GROUPS = (
    (
        "Selection",
        {
            "qgis",
            "pid",
            "profile",
            "isolated",
            "user",
            "domain",
            "language",
            "target",
            "all_targets",
            "lookup",
        },
    ),
    ("Confirmation", {"yes", "no_input", "confirm_removal"}),
    ("Output", {"json_output", "format", "quiet", "verbose", "color"}),
    ("Logging", {"log_file", "log_level"}),
    ("Help", {"help"}),
)


class CommandHelp:
    """Render frame-free help from the registered Typer parameters."""

    def parse_args(self, ctx, args):
        try:
            return super().parse_args(ctx, args)
        except Exception as error:
            _handle_usage_error(ctx, error)
            raise

    def format_help(self, ctx, formatter):
        formatter.width = _help_width(ctx, formatter.width)
        if self.help:
            formatter.write(
                fill(self.help.strip(), width=formatter.width) + "\n"
            )
            formatter.write_paragraph()
        self.format_usage(ctx, formatter)
        if ctx.parent is None:
            self.root_sections(ctx, formatter)
        elif isinstance(self, TyperGroup):
            self._section(formatter, ctx, "Commands", self._commands(ctx))
        if ctx.parent is None or not isinstance(self, TyperGroup):
            self._parameters(ctx, formatter)
        if self.epilog:
            with formatter.section(self._heading("Examples", ctx)):
                for example in self.epilog.strip().splitlines():
                    formatter.write(f"  {example.strip()}\n")

    def root_sections(self, ctx, formatter):
        for heading, names in (
            ("Development", ("project", "plugin", "package", "tools")),
            ("QGIS", ("qgis", "profile")),
            ("Components", ("forms", "resources", "i18n")),
        ):
            rows = (
                (name, self.commands[name].help)
                for name in names
                if name in self.commands
            )
            self._section(formatter, ctx, heading, rows)

    def _commands(self, ctx):
        for name in self.list_commands(ctx):
            command = self.get_command(ctx, name)
            if command is not None and not command.hidden:
                yield (
                    name,
                    (command.short_help or command.help or "").split("\n", 1)[
                        0
                    ],
                )

    def _parameters(self, ctx, formatter):
        arguments, options = [], []
        for param in self.get_params(ctx):
            if isinstance(param, TyperArgument):
                if not param.hidden:
                    arguments.append(
                        (_argument_label(param), param.help or "")
                    )
                continue
            record = param.get_help_record(ctx)
            if record:
                options.append((param.name, self._short_option_first(record)))
        self._section(formatter, ctx, "Arguments", arguments)
        if len(options) < 9 or ctx.parent is None:
            self._section(
                formatter, ctx, "Options", (row for _, row in options)
            )
            return
        groups = defaultdict(list)
        for name, row in options:
            groups[_option_group(name)].append(row)
        for heading in ("Action", *(name for name, _ in _OPTION_GROUPS)):
            self._section(formatter, ctx, heading, groups[heading])

    @staticmethod
    def _short_option_first(record):
        name, details = record
        names = name.split(", ")
        if (
            len(names) == 2
            and names[1].startswith("-")
            and not names[1].startswith("--")
        ):
            return f"{names[1]}, {names[0]}", details
        return record

    @classmethod
    def _section(
        cls, formatter, ctx, title: str, rows: Iterable[tuple[str, str]]
    ):
        rows = list(rows)
        if not rows:
            return
        with formatter.section(cls._heading(title, ctx)):
            if (
                formatter.width >= 60
                and max(len(name) for name, _ in rows) <= 28
            ):
                formatter.write_dl(rows, col_max=28)
                return
            for name, description in rows:
                formatter.write(
                    _indent_help(name, formatter.width, indent="  ") + "\n"
                )
                if description:
                    formatter.write(
                        _indent_help(description, formatter.width) + "\n"
                    )

    @staticmethod
    def _heading(text: str, ctx: typer.Context) -> str:
        if ctx.color is False or "NO_COLOR" in os.environ or os.getenv("CI"):
            return text
        return typer.style(text, bold=True)


class HelpGroup(CommandHelp, TyperGroup):
    def resolve_command(self, ctx, args):
        try:
            return super().resolve_command(ctx, args)
        except Exception as error:
            _handle_usage_error(ctx, error)
            raise

    def format_usage(self, ctx, formatter):
        if ctx.parent is None:
            formatter.write_usage(
                ctx.command_path,
                "[--project PATH] GROUP COMMAND [ARGS] [OPTIONS]",
            )
        else:
            formatter.write_usage(ctx.command_path, "COMMAND [ARGS] [OPTIONS]")


class HelpCommand(CommandHelp, TyperCommand):
    passthrough = False

    def format_usage(self, ctx, formatter):
        parts = [
            _argument_label(param)
            for param in self.get_params(ctx)
            if isinstance(param, TyperArgument)
        ]
        parts.append("[OPTIONS]")
        if self.passthrough:
            parts.append("[-- ARGS...]")
        formatter.write_usage(ctx.command_path, " ".join(parts))

    def invoke(self, ctx):
        options = ctx.params
        output = Output(
            json_mode=options.get("json_output", False)
            or options.get("format") == "json",
            quiet=options.get("quiet", False),
            verbose=options.get("verbose", False),
            color=Color(options.get("color") or Color.auto),
        )
        if output.verbose and output.quiet:
            _invalid(ctx, "Choose --quiet or --verbose")
        ctx.obj = output
        output.stage = ctx.command_path
        try:
            path = options.get("log_file")
            level = options.get("log_level")
            if path is not None:
                validate_log_path(ctx, Path(path))
            with output.open_log(
                Path(path) if path is not None else None,
                Level(level) if level else None,
            ):
                return self._run(ctx, output)
        except typer.BadParameter as error:
            _invalid(ctx, error.format_message())
        except _OPERATION_ERRORS as error:
            output.diagnostic("error", message(error), "red")
            raise typer.Exit(1) from None

    def _run(self, ctx: typer.Context, output: Output):
        try:
            with output.collect_warnings(
                logging.getLogger("qgsmith.features")
            ):
                return super().invoke(ctx)
        except (typer.Exit, typer.Abort, typer.BadParameter):
            raise
        except KeyboardInterrupt:
            output.diagnostic("error", "Operation interrupted.", "red")
            raise typer.Exit(1) from None
        except _OPERATION_ERRORS as error:
            if isinstance(error, CleanBuildError):
                removed = [str(path) for path in error.removed]
                updated = [str(path) for path in error.updated]
                error = PartialFailure(
                    f"{message(error)}. Fix the failure and rerun the build.",
                    data={"removed": removed, "updated": updated},
                    text="\n".join(
                        [
                            *(f"Removed {message(path)}" for path in removed),
                            *(f"Updated {message(path)}" for path in updated),
                        ]
                    ),
                )
            if (
                isinstance(error, (BuildCommitError, CommitError))
                and error.updated
            ):
                paths = [str(path) for path in error.updated]
                error = PartialFailure(
                    f"{message(error)}. Fix the write failure and "
                    "rerun the same command.",
                    data={"updated": paths},
                    text="\n".join(f"Updated {path}" for path in paths),
                )
            reason = message(error)
            if isinstance(error, PartialFailure):
                output.result(
                    {**error.data, "recovery": reason},
                    error.text,
                    complete=False,
                )
            output.log(logging.ERROR, reason)
            output.diagnostic("error", reason, "red")
            raise typer.Exit(
                3 if isinstance(error, PartialFailure) else 1
            ) from None
        except Exception as error:
            unexpected(error, output)
            raise typer.Exit(1) from None


class PassthroughCommand(HelpCommand):
    """Reserve tokens after the first -- for the child process."""

    passthrough = True

    def parse_args(self, ctx, args):
        split = args.index("--") if "--" in args else len(args)
        passthrough = args[split + 1 :]
        super().parse_args(ctx, args[:split])
        if ctx.resilient_parsing and split < len(args):
            ctx.meta["complete_passthrough"] = True
        ctx.args = passthrough
        return passthrough

    def get_params(self, ctx):
        # Typer uses this list to complete both option names and values.
        # After -- only the child process owns the remaining arguments.
        if ctx.resilient_parsing and ctx.meta.get("complete_passthrough"):
            return []
        return super().get_params(ctx)


def _argument_label(param: TyperArgument) -> str:
    # Build the usage label from argument metadata, independent of how
    # Typer and its parser format or decorate metavariables.
    label = param.metavar or (param.name or "").upper()
    if param.metavar is None and param.nargs != 1:
        label += "..."
    return label if param.required else f"[{label}]"


def _option_group(option: str | None) -> str:
    return next(
        (name for name, options in _OPTION_GROUPS if option in options),
        "Action",
    )


def _indent_help(text: str, width: int, *, indent: str = "    ") -> str:
    return fill(
        text,
        width=width,
        initial_indent=indent,
        subsequent_indent="    ",
        break_on_hyphens=False,
    )


def _help_width(ctx: typer.Context, fallback: int) -> int:
    if ctx.terminal_width:
        return ctx.terminal_width
    stream = sys.stderr if ctx.meta.get("help_to_stderr") else sys.stdout
    try:
        width = os.get_terminal_size(stream.fileno()).columns
    except (AttributeError, OSError, ValueError):
        return fallback
    return width or fallback


def _handle_usage_error(ctx: typer.Context, error: Exception) -> None:
    # Typer uses different exception classes across versions and does not
    # always attach a context to parse errors.
    format_message = getattr(error, "format_message", None)
    if (
        not ctx.resilient_parsing
        and getattr(error, "exit_code", None) == 2
        and callable(format_message)
    ):
        _invalid(ctx, format_message())


def _invalid(ctx: typer.Context, text: str) -> NoReturn:
    typer.echo(f"error: {message(text)}", err=True)
    ctx.meta["help_to_stderr"] = True
    typer.echo(ctx.get_help(), err=True, color=ctx.color)
    raise typer.Exit(2) from None
