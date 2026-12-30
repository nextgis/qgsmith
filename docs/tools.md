# Development tools

`tools setup` takes any combination of `vscode`, `pre-commit`, `ruff` and
`gitignore`, or `--all` for all four. `tools list` reports executable
availability and project configuration; `tools check [NAME...]` checks
local settings without writing files or downloading templates. Add
`--install` with `pre-commit` to install Git hooks.

`tools setup --all --dry-run` lists planned files without discovery or
network access. `tools setup vscode --diff` renders configuration changes
without applying them, including changes to the Python wrapper's permissions
when needed. `tools check vscode` requires an executable interpreter on POSIX.
Diffs for `gitignore` use the upstream templates; neither preview installs
hooks. Pass `--qgis` to a VS Code diff if runtime selection is ambiguous.

## Command output and automation

`--json` writes results as a single object with `schemaVersion`, `data` and
`warnings`. The existing i18n `--format json` report remains available.
`--log-file PATH` writes diagnostic events to a new file or appends to a
previous qgsmith diagnostic log. Use a separate path from command inputs
and outputs, without symbolic or hard links. `--log-level DEBUG` adds detail.
Results go to stdout, progress and diagnostics to stderr. Prompts
require a terminal on stdin and stderr and are disabled in CI, in JSON mode,
and with `--no-input`.

In interactive selection lists, use Up and Down to move, Enter to confirm,
and Ctrl+C to cancel. A saved selection or default is labeled separately
from the `>` cursor. On a basic terminal the same choices are numbered.
`qgis list` and `i18n stats` use comparison tables when they fit and switch
to labeled records on narrow terminals. `--color never` suppresses color;
`--quiet` keeps results and diagnostics while hiding progress.

Exit codes: `0` success, `1` operation failed, `2` invalid input, and `3`
confirmed partial completion. On code `3`, review the completed results and
recovery instructions before retrying.
