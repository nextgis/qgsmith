# SPDX-License-Identifier: GPL-2.0-or-later

import json
import logging
import os
import re
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import TracebackType
from typing import Annotated, TextIO

import typer
from rich.console import Console
from rich.live import Live
from rich.spinner import Spinner
from rich.text import Text
from tomlkit.exceptions import TOMLKitError

from qgsmith.features.build.builder import BuildError
from qgsmith.features.package.packager import PackError
from qgsmith.features.package.publishing.errors import PublicationError
from qgsmith.features.package.publishing.source import PublicSourceError
from qgsmith.features.package.validation.scanning import ArchiveScanError
from qgsmith.features.plugin.installer import InstallError
from qgsmith.features.profile.probe import QgisProfileError
from qgsmith.features.profile.resolver import ProfileError
from qgsmith.features.project.configuration import ConfigurationError
from qgsmith.features.project.context import (
    ProjectContext,
    ProjectLocator,
    ProjectNotFoundError,
)
from qgsmith.features.project.creation.initializer import (
    InitError as CreationError,
)
from qgsmith.features.project.metadata import MetadataError
from qgsmith.features.project.setup import InitError
from qgsmith.features.qgis.probe import QgisProbeError
from qgsmith.features.qgis.selection import (
    QgisSelectionError,
    is_flatpak_selector,
)
from qgsmith.features.qgis.service import QgisDiscoveryService
from qgsmith.features.tools.gitignore import GitignoreDownloadError
from qgsmith.features.tools.pre_commit import PreCommitInstallationError

from .logging_path import open_diagnostic_log
from .tables import Column, print_rows


class Color(str, Enum):
    auto = "auto"
    always = "always"
    never = "never"


class Level(str, Enum):
    debug = "DEBUG"
    info = "INFO"
    warning = "WARNING"
    error = "ERROR"


Json = Annotated[bool, typer.Option("--json", help="Print a JSON result.")]
Quiet = Annotated[
    bool, typer.Option("--quiet", "-q", help="Suppress progress.")
]
Verbose = Annotated[
    bool, typer.Option("--verbose", "-v", help="Show additional details.")
]
ColorOption = Annotated[
    Color, typer.Option("--color", help="Control color in command output.")
]
LogFile = Annotated[
    Path | None,
    typer.Option(
        "--log-file", help="Append a diagnostic log to PATH.", metavar="PATH"
    ),
]
LogLevel = Annotated[
    Level | None,
    typer.Option(
        "--log-level",
        case_sensitive=False,
        help="Log detail (default: INFO); requires --log-file.",
    ),
]

EXPECTED = (
    ArchiveScanError,
    BuildError,
    ConfigurationError,
    CreationError,
    GitignoreDownloadError,
    InitError,
    InstallError,
    MetadataError,
    OSError,
    PackError,
    PreCommitInstallationError,
    ProjectNotFoundError,
    ProfileError,
    PublicationError,
    PublicSourceError,
    QgisProfileError,
    QgisProbeError,
    QgisSelectionError,
    SyntaxError,
    TOMLKitError,
    ValueError,
)
_PREFIX = re.compile(
    r"(?i)\b(authorization|password|token|secret|api[-_]?key)\s*[:=]\s*[^\r\n]+"
)
_URL = re.compile(r"(?i)https?://[^\s'\"<>]+")
_SECRET_NAME = re.compile(r"TOKEN|PASSWORD|SECRET|API_?KEY|CREDENTIAL", re.I)


@dataclass(frozen=True)
class Invocation:
    """Keep the caller's working directory separate from the plugin project."""

    cwd: Path
    explicit_project: Path | None

    def path(self, value: Path | None) -> Path | None:
        return (
            Path(os.path.abspath(self.cwd / value))
            if value is not None
            else None
        )

    def qgis_selector(self, value: str | None) -> str | None:
        if value and value.isascii() and value.isdecimal():
            service = QgisDiscoveryService.for_current_platform()
            for number, item in enumerate(service.numbered_installations(), 1):
                if str(number) == value:
                    return item.command.installation_selector
            raise typer.BadParameter(
                f"Invalid QGIS number '{value}'; run `qgsmith qgis list`"
            )
        if (
            value
            and ("/" in value or "\\" in value)
            and not is_flatpak_selector(value)
        ):
            return str((self.cwd / value).resolve())
        return value

    def project_output(
        self, project: ProjectContext, value: Path | None
    ) -> Path | None:
        path = self.path(value)
        if path is None:
            return None
        path = Path(os.path.abspath(path))
        if not path.is_relative_to(project.root):
            raise typer.BadParameter(
                "Choose an output inside the selected project",
                param_hint="--output",
            )
        return path.relative_to(project.root)

    def project(self) -> ProjectContext:
        locator = ProjectLocator()
        if self.explicit_project is None:
            return locator.discover(self.cwd)
        try:
            return locator.at(self.explicit_project)
        except (
            ProjectNotFoundError,
            OSError,
            TOMLKitError,
            ValueError,
        ) as error:
            raise typer.BadParameter(
                f"{message(error)}. Select a directory with a valid "
                "pyproject.toml.",
                param_hint="--project",
            ) from None


class Output:
    """Separate results, progress and diagnostics for one command."""

    def __init__(
        self,
        *,
        json_mode: bool = False,
        quiet: bool = False,
        verbose: bool = False,
        color: Color = Color.auto,
    ):
        self.json = json_mode
        self.quiet = quiet
        self.verbose = verbose
        self.color = color
        self.warnings: list[str] = []
        self._warnings_shown = 0
        self.stage = "Running command"
        self._log = None
        self._level = logging.INFO

    @contextmanager
    def open_log(
        self, path: Path | None, level: Level | None
    ) -> Iterator[None]:
        if path is None and level is not None:
            raise typer.BadParameter(
                "Specify --log-file", param_hint="--log-level"
            )
        self._level = (
            logging.getLevelName(level.value) if level else logging.INFO
        )
        with open_diagnostic_log(path) if path else nullcontext() as stream:
            self._log = stream
            try:
                yield
            finally:
                self._log = None

    @contextmanager
    def progress(self, stage: str) -> Iterator[None]:
        stage = message(stage).replace("\n", " ").replace("\t", " ")
        self.stage = stage
        self.log(logging.INFO, stage)
        if self.json or self.quiet:
            yield
            return
        if not self.can_animate(stderr=True):
            typer.echo(stage, err=True)
            yield
            return
        console = self.console(stderr=True)
        spinner = Spinner("line", Text(stage), style="cyan")
        with Live(
            spinner,
            console=console,
            transient=True,
            redirect_stdout=False,
            redirect_stderr=False,
        ):
            yield

    def console(self, *, stderr: bool = False) -> Console:
        """Use the width and capabilities of the destination stream."""
        stream = sys.stderr if stderr else sys.stdout
        columns = os.getenv("COLUMNS")
        width = int(columns) if columns and columns.isdecimal() else 0
        height = None
        if stream.isatty():
            try:
                size = os.get_terminal_size(stream.fileno())
                width = width or size.columns
                height = size.lines or None
            except (AttributeError, OSError, ValueError):
                pass
        color = self.uses_color(stderr=stderr)
        return Console(
            file=stream,
            width=width or 80,
            height=height,
            markup=False,
            highlight=False,
            force_terminal=color or self.can_animate(stderr=stderr),
            color_system="auto" if color else None,
            no_color=not color,
        )

    def can_animate(self, *, stderr: bool) -> bool:
        stream = sys.stderr if stderr else sys.stdout
        return (
            stream.isatty()
            and not os.getenv("CI")
            and os.getenv("TERM") != "dumb"
        )

    def uses_color(self, *, stderr: bool = False) -> bool:
        if self.json or self.color is Color.never:
            return False
        if self.color is Color.always:
            return True
        return "NO_COLOR" not in os.environ and self.can_animate(stderr=stderr)

    @contextmanager
    def collect_warnings(self, logger: logging.Logger) -> Iterator[None]:
        """Collect feature warnings for the current command."""
        output = self

        class Capture(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                output.warning(record.getMessage(), display=False)

        handler = Capture(logging.WARNING)
        propagated = logger.propagate
        logger.addHandler(handler)
        logger.propagate = False
        try:
            yield
        finally:
            logger.removeHandler(handler)
            logger.propagate = propagated
            self.flush_warnings()

    def detail(self, text: str) -> None:
        text = message(text)
        self.log(logging.DEBUG, text)
        if self.verbose and not self.json and not self.quiet:
            typer.echo(text, err=True)

    def can_prompt(self, no_input: bool) -> bool:
        """Use stdin only when a human can see the prompt on stderr."""
        return (
            not no_input
            and not self.json
            and not os.getenv("CI")
            and sys.stdin.isatty()
            and sys.stderr.isatty()
        )

    def warning(self, text: str, *, display: bool = True) -> None:
        text = message(text)
        self.warnings.append(text)
        self.log(logging.WARNING, text)
        if display:
            self.flush_warnings()

    def flush_warnings(self) -> None:
        if not self.json:
            for warning in self.warnings[self._warnings_shown :]:
                self.diagnostic("warning", warning, "yellow")
        self._warnings_shown = len(self.warnings)

    def result(
        self, data: object, text: str, *, complete: bool = True
    ) -> None:
        self.flush_warnings()
        if self.json:
            typer.echo(result_json(data, self.warnings))
        elif text:
            typer.echo(text)
        if complete:
            self.log(logging.INFO, "Completed")

    def success(self, data: object, label: str, text: str) -> None:
        """Highlight a successful action while keeping its result copyable."""
        if not self.uses_color():
            self.result(data, f"{label} {text}")
            return
        self.flush_warnings()
        typer.echo(
            f"{typer.style(label, fg='green', bold=True)} {text}", color=True
        )
        self.log(logging.INFO, "Completed")

    def table(
        self,
        data: object,
        columns: Sequence[Column],
        rows: Sequence[Sequence[str]],
        *,
        empty: str = "",
    ) -> None:
        """Render text rows without changing the machine-readable result."""
        if self.json or not rows:
            self.result(data, empty)
            return
        self.flush_warnings()
        print_rows(self.console(), columns, rows)
        self.log(logging.INFO, "Completed")

    def diagnostic(self, prefix: str, text: str, color: str) -> None:
        colored = self.uses_color(stderr=True)
        label = (
            typer.style(f"{prefix}:", fg=color, bold=True)
            if colored
            else f"{prefix}:"
        )
        typer.echo(f"{label} {text}", err=True, color=colored)

    def log(self, level: int, event: str) -> None:
        if self._log is not None and level >= self._level:
            self._log.write(
                f"{logging.getLevelName(level)} {message(event)}\n"
            )
            self._log.flush()


class OperationError(RuntimeError):
    """An expected feature failure with a message suitable for CLI display."""


class PartialFailure(OperationError):
    """Carry completed results and a recovery instruction to the CLI."""

    def __init__(
        self, reason: str, *, data: dict[str, object], text: str = ""
    ):
        super().__init__(reason)
        self.data = data
        self.text = text


def invocation(ctx: typer.Context) -> Invocation:
    return ctx.find_root().obj


def result_json(data: object, warnings: list, *, default=None) -> str:
    """Encode a versioned result envelope without terminal formatting."""
    return json.dumps(
        {"schemaVersion": 1, "data": data, "warnings": warnings},
        ensure_ascii=False,
        default=default,
    )


def message(value: object) -> str:
    """Remove URL credentials and common credential fields from diagnostics."""
    text = _URL.sub(_safe_url, str(value))
    text = _PREFIX.sub(r"\1=[redacted]", text)
    for key, secret in os.environ.items():
        if secret and len(secret) >= 4 and _SECRET_NAME.search(key):
            text = text.replace(secret, "[redacted]")
    return "".join(c for c in text if c.isprintable() or c in "\n\t")


def _safe_url(match: re.Match[str]) -> str:
    url = match.group()
    if any(character in url for character in "@?#"):
        return "[URL omitted]"
    return url


def unexpected(error: Exception, output: Output) -> None:
    """Record exception structure without messages, arguments or locals."""
    output.log(logging.ERROR, "Unexpected command failure")
    try:
        with NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix="qgsmith-",
            suffix=".log",
            delete=False,
        ) as report:
            report.write(f"Stage: {output.stage}\n")
            _write_chain(report, error)
        text = f"Unexpected failure. Diagnostic log: {report.name}"
    except OSError:
        text = "Unexpected failure. Could not write a diagnostic log."
    output.diagnostic("error", text, "red")


def _write_chain(report: TextIO, error: BaseException | None) -> None:
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        report.write(f"Exception: {type(error).__name__}\n")
        _write_frames(report, error.__traceback__)
        error = error.__cause__ or (
            None if error.__suppress_context__ else error.__context__
        )


def _write_frames(report: TextIO, traceback: TracebackType | None) -> None:
    while traceback is not None:
        code = traceback.tb_frame.f_code
        filename = Path(code.co_filename).name
        report.write(f"  {filename}:{traceback.tb_lineno} {code.co_name}\n")
        traceback = traceback.tb_next
