# Translating QGIS plugins with qgsmith

## Command-line quick start

Run `qgsmith -h` for command groups, `qgsmith package -h` for a group's
actions, and `qgsmith package build -h` for arguments and examples. A group
with no action displays the same help. `qgsmith -V` prints the installed version.

```bash
qgsmith project create maps --layout src --no-setup
qgsmith --project maps project build
qgsmith --project maps package build -o artifacts
qgsmith package info artifacts/maps-0.1.0.zip --tree
qgsmith --project maps package check artifacts/maps-0.1.0.zip
qgsmith qgis list --json
```

`--project PATH` selects that exact project directory; without it, qgsmith
searches the working directory and its parents. Explicit paths such as
`-o artifacts` are relative to the invocation directory. Configured paths
and defaults are relative to the project. `package info` and `qgis list`
work without a project. `qgis list` searches afresh without launching or
probing QGIS and does not cache its results.

`project setup` records an existing QGIS installation and profile and can
configure VS Code. It does not create a virtual environment. `--qgis` accepts
an executable path, a version, or a distribution when the match is unique.
`plugin install` and `plugin uninstall` accept `-o PATH` for an explicit
installation directory. Uninstallation and `plugin install --force` require
an installation recorded by qgsmith and refuse to remove a directory with
untracked or modified files. Editing sources linked by an editable install
does not block a reinstall.
`package publish --all --dry-run` checks and previews the configured targets;
`package check --target official --offline` applies the configured official
target's checks without verifying public links or source repositories.
After a partial publication, qgsmith reports the SHA-256 and path to the
verified ZIP under `.qgsmith/publication-recovery/`. Check the failed
destination's state before retrying with that archive.

`tools setup` takes any combination of `vscode`, `pre-commit`, `ruff` and
`gitignore`. It configures only the named tools. Add `--install` with
`pre-commit` to install Git hooks. Only `gitignore` downloads templates.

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

## Translation guide

Start with [Your first translation](translations/start.md) to create a
German catalog and add a working zoom button to the QGIS toolbar.
If you already maintain translations, choose the task you want to complete.

| I want to… | Read |
| --- | --- |
| Choose a key, mark a dictionary or translate a Designer form | [Writing translatable code](translations/messages.md) |
| Add languages, split catalogs or share a library | [Configuring catalogs](translations/catalogs.md) |
| Edit translations or exchange files with a translator | [Updating and exchanging translations](translations/exchange.md) |
| Change languages and unload a plugin safely | [Loading translations in QGIS](translations/runtime.md) |
| Check coverage and diagnose a missing translation in a ZIP | [Checking a release](translations/release.md) |
| Check format restrictions or migrate old settings | [Translation reference](translations/reference.md) |
| Look up a method signature or exception | [Runtime API](translations/api.rst) |

For the options supported by your installed version, run `qgsmith i18n --help`
or add `--help` to a command, for example `qgsmith i18n update --help`.

```{toctree}
:caption: Translations
:maxdepth: 2
:hidden:

translations/start
translations/messages
translations/catalogs
translations/exchange
translations/runtime
translations/release
translations/reference
translations/api
```
