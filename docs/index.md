# Translating QGIS plugins with qgsmith

## Arch Linux

With `base-devel` and Git installed, run the following from the repository
root to build the development package from the upstream `master` branch:

```bash
cd packaging/archlinux
makepkg -si
```

The `qgsmith-git` package installs completions for Bash, Zsh and Fish in
their system directories. Start a new shell to pick them up. Bash requires
`bash-completion` for automatic loading. For other installation methods,
use `qgsmith --show-completion` to inspect the script for your shell or
`qgsmith --install-completion` to install it for your user.

## Command-line quick start

Run `qgsmith -h` for command groups, `qgsmith package -h` for a group's
actions, and `qgsmith package build -h` for arguments and examples. A group
with no action displays the same help. `qgsmith -V` prints the installed version.

```bash
qgsmith project create maps --template minimal --layout src --no-input --no-setup
qgsmith --project maps project info
qgsmith --project maps project check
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

Run `qgsmith project create` in a terminal to choose a template, layout and
plugin metadata. Choose `minimal` for a skeleton, `processing` for a provider
with an example algorithm, or `dock` or `dialog` for a panel or dialog opened
from the Plugins menu. Add `--with-tests` to generate a pytest smoke test.
Prefer Python identifiers such as `my_plugin`. QGIS supports `my-plugin`,
but importing it requires dynamic or relative imports. `project create`
warns once and keeps the requested plugin name.

For `qgsmith project create maps`, choose the layout relative to `pyproject.toml`:

| Layout | Plugin entry point |
| --- | --- |
| `--layout root` (CLI default) | `__init__.py` |
| `--layout flat` | `maps/__init__.py` |
| `--layout src` | `src/maps/__init__.py` |

Creation preserves unrelated files in an existing directory. If any planned
file already exists, qgsmith lists the conflicts and stops. For an existing
plugin, use `project setup` to configure it. On Windows, create projects on
a local drive without junctions in the destination path.

`project info` shows metadata, paths, components and the saved QGIS selection
without launching QGIS. `project check` checks the configuration, package
structure, metadata, Python syntax, forms, resources and translations without
writing build outputs. Use `--strict` to treat warnings as errors.

### Migrating an existing plugin

Start in the directory that should contain `pyproject.toml`, or select it
with `--project`. No existing `pyproject.toml` is required. Inspect the
proposed additions before applying them:

```bash
qgsmith project migrate --dry-run
qgsmith project migrate
qgsmith project check
qgsmith package build
```

The command reads QGIS metadata from the plugin directory. Use `--source`
with a path relative to the working directory if several plugins are present.
It imports the display name, version, author, QGIS compatibility, descriptions,
URLs, tags, flags, dependencies and supported translations. Existing TOML
values take precedence. Review warnings for settings that need manual work.

Before writing, `project migrate` compares the original `[general]` values
with the metadata generated from the proposed TOML. Changed or missing
values block cleanup. The comparison ignores surrounding whitespace,
equivalent boolean spellings and spaces between tags.

Set `tool.qgsmith.experimental` to override the prerelease flag inferred
from the project version. Localized authors use the same structure as
`project.authors`. For example, to change just the Russian contact address:

```toml
[project]
authors = [{ name = "Maps Team", email = "maps@example.org" }]

[tool.qgsmith.locales.ru]
authors = [{ email = "ru@example.org" }]
```

This generates `author[ru]=Maps Team` and `email[ru]=ru@example.org`.
Changing the primary name also updates the inherited name. A localized
name alone inherits the primary email address. QGIS metadata uses the
first author in each list.

If multiple configurations are detected, choose one interactively or pass
`--from`. The selected configuration is read alongside `metadata.txt`:

| `--from` | Input and scope |
| --- | --- |
| `metadata` | Only `metadata.txt` |
| `nextgis-setup` | `[tool.qgspb]` and early `[tool.qgsmith]`: package data, forms, resources, exclusions and TS catalogs. Metadata can already be in TOML. |
| `pb_tool` | `pb_tool.cfg`: package name, forms, resources, extras, exclusions and translation catalogs |
| `qgis-plugin-ci` | A single qgis-plugin-ci configuration: plugin source, project slug and translation languages |
| `.qgis-plugin-ci`, `setup.cfg`, `pyproject.toml` | Choose a specific YAML file, `[qgis-plugin-ci]` section or `[tool.qgis-plugin-ci]` table |

For NextGIS projects, applying the plan replaces the listed obsolete
`tool.qgsmith` keys. The wizard never runs `setup.py`. It offers to remove
recognized NextGIS builder scripts and `tool.qgspb` separately after saving.
Translation errors allow migration but block cleanup and can prevent a build.
Run `qgsmith i18n check` for details.

In `build.files`, a glob source such as `src/maps/icons/**/*.svg` with
`target = "icons"` preserves subdirectories under `src/maps/icons/`.
Use `target = "."` for the package root. Empty matches are allowed.
For a literal source, the target remains a filename.

For automation, `--yes` applies the plan and skips optional cleanup.
`--json` and `--no-input` disable prompts. For example:

```bash
qgsmith --project ./maps project migrate --from pb_tool --dry-run --json
qgsmith --project ./maps project migrate --from pb_tool --yes
```

After saving, the wizard offers to remove the selected legacy settings and
the imported `metadata.txt`. It lists the affected files and sections first.
Decline if you still load the plugin directly from source or use the old CI
workflow. qgsmith generates `metadata.txt` in the build output. If metadata
or component planning fails, cleanup is disabled. You can repeat migration
after correcting the project.

Compare the ZIP contents before releasing. qgsmith discovers Python modules
recursively; pb_tool's Python allowlist and Sphinx build
may need manual adjustments. Review the installed package name and catalog
paths. CI publishing, Transifex, security exemptions and custom Qt commands
are not imported.

### Extra metadata fields

`[tool.qgsmith.metadata.extra]` adds single-line strings to `[general]` in
the generated `metadata.txt` for directory builds, installation and ZIPs.
Standard QGIS fields and case-insensitive duplicates are rejected.

```toml
[tool.qgsmith.metadata.extra]
vendor = "NextGIS"
buildId = "{project.name}-{project.version}-{git.short_commit}"
commitSha1 = "{git.commit}"
commitNumber = "{git.count}"
dateTime = "{build.datetime:%Y-%m-%dT%H:%M:%SZ}"
```

`project migrate --from pb_tool` supplies the last three templates.
Other custom fields are imported literally. Use `{{` and `}}` for literal
braces in hand-written values. Migration preserves existing TOML values.

`{build.date}` and `{build.datetime}` use UTC and honor `SOURCE_DATE_EPOCH`
in seconds. `{git.datetime}` uses the HEAD commit time. Dates accept a
format such as `:%Y%m%d`. Git values require a checkout at the project root.
`{git.branch}` requires an attached branch and `{git.tag}` an exact tag.
Unavailable Git data skips the affected field with a warning; strict mode
treats this as an error. Without templates, Git and the clock are unused.

### Selecting and running QGIS

`qgsmith qgis list` numbers native and Flatpak installations of QGIS and
NextGIS QGIS. Use `qgsmith qgis info 2` to inspect the second entry or
`qgsmith qgis use 2` to save it. The `Active` column marks the project choice.
Numbers refer to the current list. For automation, use the stable selector
printed by `qgis use` or returned by `qgis list --json`.
Flatpak selectors include the installation scope, application ID, architecture
and branch. For example, to inspect a system-wide NextGIS LTR installation:

```bash
qgsmith qgis info system:com.nextgis.ngqgis.ltr/x86_64/stable
```

Use `qgsmith qgis info` to inspect a runtime and `qgsmith qgis use /usr/bin/qgis`
to save the selection for the project. Replace the path with your installation.
`qgis python` runs the selected interpreter with PyQGIS on its import path.
Pass interpreter arguments after `--`. Scripts that need a `QgsApplication`
must create and initialize it themselves. `qgis shell` opens a child shell.

```bash
qgsmith qgis python -- -c "from qgis.core import Qgis; print(Qgis.QGIS_VERSION)"
qgsmith qgis run example.qgz --no-splash --no-plugins
qgsmith qgis ps --json
```

`qgis run` returns after starting the process. Use `--wait` to wait for exit.
On Linux, `qgis ps` lists detected instances. `qgis stop --pid PID` asks the
main window to close. Respond to any unsaved changes prompt in QGIS.
`qgis restart --pid PID` checks whether it can reproduce the launch before
requesting closure and waits for the original process to exit. Both commands
require a verifiable local X11 or XWayland window, XRes and Linux pidfds.

To inspect a trusted Qt Designer file with QGIS widgets, run
`qgsmith forms preview forms/settings.ui`. Close the preview window to return
to the terminal. The preview uses a temporary profile. Custom widgets can
execute Python code.

### Configuring a plugin project

`profile list` shows user profiles and project-local profiles. To keep test
settings separate from your usual QGIS configuration, run these commands
from the plugin project after choosing an installation:

```bash
qgsmith profile create dev --isolated
qgsmith profile use dev --isolated
qgsmith profile info
qgsmith plugin install --editable
qgsmith plugin info
```

Isolated profiles live in `.qgsmith/profiles/`. New profiles default to the
user scope. Use `--user` or `--isolated` to distinguish identical names.
`profile use` saves a separate choice for each installation, including
NextGIS LTR and Edge. A one-off `qgis run --profile dev --isolated`
does not change it. Before removing a profile, close QGIS and select a
different profile. Review `profile remove dev --isolated --dry-run` first:
removal deletes the profile's settings and installed plugins. It requires
process discovery on Linux and stops if the profile might still be in use.

`plugin enable` and `plugin disable` change autoload for the next QGIS
session. `plugin info` reports installation, autoload and session state
separately. Live `load`, `unload` and `reload` require a DevTools interface
that is not yet available. With `--now`, qgsmith skips the session action
if no instance is running. If it cannot verify that or contact the instance,
it stops before changing files.

`project watch --no-reload` builds once and groups subsequent edits into
rebuilds until Ctrl+C. Fix a reported error and save the file to retry.
`--run` requests a QGIS launch after a successful build if no matching
instance is running. Automatic plugin reload is currently unavailable.

`project setup` records an existing QGIS installation and profile and can
configure VS Code. It does not create a virtual environment. `--qgis` accepts
an executable path, a version, or a distribution when the match is unique.
`plugin install` and `plugin uninstall` accept `-o PATH` for an explicit
installation directory. Uninstallation and `plugin install --force` require
an installation recorded by qgsmith and refuse to remove a directory with
untracked or modified files. Editing sources linked by an editable install
does not block a reinstall.

`project build` and `package build` reuse verified generated files when
their inputs and Qt tools match. Use `--force` to rerun generators, or
`--clean` to remove verified build files before generation. For `project
build`, `-o` selects the build directory to clean. For `package build`,
`-o` selects the ZIP directory; `--clean` still uses the configured build
directory. A failed clean build reports any files already removed.
`package build` checks Git status before writing files. Staged, unstaged or
untracked changes prompt for confirmation. Use `--yes` to accept them in CI
or with `--json`. Ignored files do not trigger the prompt. `--force` only
controls regeneration.

The ZIP comment contains JSON with the qgsmith version,
plugin display name and version. In a Git checkout it also records the HEAD
commit (when available) and whether the working tree had changes before
the build. Inspect it with `qgsmith package info ARCHIVE` or `unzip -z`.
Both settings below default to `true`:

```toml
[tool.qgsmith.package.metadata]
enabled = true
git-info = true
```

Set `git-info = false` to omit the Git object or `enabled = false` to omit
the entire ZIP comment. Neither setting affects the confirmation prompt or
the fields in `[tool.qgsmith.metadata.extra]`.

`package build` replaces an existing ZIP only when its identity and contents
match a qgsmith receipt. For an explicit output outside the configured
package directory, the receipt stays in `.qgsmith/archives` in the project.
`--force` does not bypass this check. Without a ZIP argument, `package check`
and `package publish` use a private temporary archive.

`project clean --dry-run` lists verified files in the configured build output
without changing the project. Add `--dist` to include owned ZIP archives in
the configured package output, or `--all` to include archives and verified
build cache files. `--cache` adds only the cache scope; ordinary builds do
not currently produce a verified cache. Cleanup preserves source files,
modified or unmanaged outputs and editable installation targets. To apply
the plan unattended, pass `--yes`.

`package publish --all --dry-run` checks and previews the configured targets;
`package check --target official --offline` applies the configured official
target's checks without verifying public links or source repositories.
Write percentages and URLs literally in `changelog`, for example `20%`
or `release%20notes`. In `metadata.txt`, `%%` represents one literal percent
and `%%%%` represents two. All archives follow this rule, regardless of ZIP
comments. A stray `%` is preserved with a warning; `package check --strict`
rejects it. Standard INI references such as `%(name)s` are resolved.
After a partial publication, qgsmith reports the SHA-256 and path to the
verified ZIP under `.qgsmith/publication-recovery/`. Check the failed
destination's state before retrying with that archive.

### Versioned release notes

To use [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), explicitly
connect the Markdown file in `pyproject.toml`. Inline text and plain text
files remain available. No history file is discovered automatically.

```toml
[tool.qgsmith.changelog]
file = "CHANGELOG.md"
format = "keep-a-changelog"  # default
history = "all"             # default

[tool.qgsmith.locales.ru]
changelog = { file = "CHANGELOG.ru.md" }
```

Use `## [Unreleased]` first, then `## [1.2.3] - 2026-12-30` in descending
version order, with categories such as `### Fixed` and lists of changes.
Run `qgsmith project check` to check the structure. Every translated release
must have the same version and date in the base file. Missing translations
inherit the entire base entry in `changelog[ru]`. Custom plugin interfaces
can read these fields; the stock QGIS plugin manager displays `changelog`.

`history` limits the compact text in `metadata.txt` to all versions through
the project version (`"all"`), its major series (`"major"`), that version
alone (`"current"`), or a positive integer number of entries including it.
The ZIP contains the full original files at their project-relative paths.

`qgsmith package build` includes pending changes separately, outside the
history limit. With Git available, development ZIP names include `-g` and
the short commit ID. The plugin version always comes from `project.version`.
If the corresponding `v` tag points to another commit, the development
build warns and `qgsmith package build --release` fails.

Use `qgsmith package build --release` for a publishable Markdown archive.
A stable release requires an exact entry. A prerelease without its own entry
uses nonempty `Unreleased` under the prerelease version. Release builds omit
other pending changes and the Git filename suffix. A comment in `metadata.txt`
identifies the base file and build mode so that publication can extract just
the selected Markdown body from the ZIP even with ZIP comments disabled.

### Forgejo releases

Configure a target and sign in to the same host with Forgejo CLI (`fj`).
Use a unique release title. Both `tag` and `title` default to `v{version}`.

```toml
[tool.qgsmith.publish.forgejo]
provider = "forgejo"
server = "https://git.nautilus.so"
repository = "owner/maps"
```

```sh
fj -H git.nautilus.so whoami
qgsmith package publish dist/maps-1.2.3.zip --target forgejo --dry-run
qgsmith package publish dist/maps-1.2.3.zip --target forgejo
```

Create the tag before publishing. qgsmith passes the release notes and ZIP
to `fj release create`, marks prereleases by plugin version, and downloads
the attachment to verify SHA-256. An identical ZIP is skipped. `fj` 0.7.0
selects attachments by release title and has no atomic replacement command.
Conflicting or missing attachments require manual review, even with
`--replace`. If creation was interrupted, inspect the release before retrying.

### Development tools

For GitHub Actions or GitLab CI, use `qgsmith tools setup --ci github` or
`qgsmith tools setup --ci gitlab`. This creates `.github/workflows/plugin.yml`
or `.gitlab-ci.yml` and two scripts under `.github/` or `.gitlab/`.
Check `--diff` before replacing existing CI. Set `PACKAGES_INDEX` to the
HTTPS simple index URL hosting the pinned wheels, `PACKAGES_USERNAME` to
its user, and `PACKAGES_TOKEN` to a read-only secret. Use Actions variables
for the first two on GitHub and CI/CD variables on GitLab. Restrict secrets
to trusted branches and tags. Fork pull requests do not run these jobs.

For `--release`, configure `[tool.qgsmith.publish.github]` with
`provider = "github"`, `repository = "owner/maps"`, `tag = "v{version}"`.
For GitLab use `[tool.qgsmith.publish.gitlab]`, `provider = "gitlab"`,
`repository = "gitlab.com/group/maps"` and the same tag pattern.
GitHub grants `contents: write` only to the release job. GitLab requires
a protected `GITLAB_TOKEN` scoped to the `release` environment for `glab`.
The jobs assume Linux x86-64 containers with apt packages for `gh` or `glab`.

Generate a Forgejo Actions workflow with `qgsmith tools setup --ci forgejo`.
Add `--release` to publish on `v{version}` tag pushes using the `forgejo`
target above. Preview with `--diff` or `--dry-run`. Updating a different
existing file requires confirmation (`--yes` for unattended replacement).
Repeat `--release` when regenerating to keep publication enabled.
`tools list` reports an existing workflow. `tools check --ci forgejo`
checks that all three files exist without contacting the runner.

The generated `.forgejo/workflows/plugin.yml`, `.forgejo/setup.sh` and
`.forgejo/install.sh` belong to the plugin project. Review them before
pushing. The workflow runs on pushes to `main` or `master` and on manual
dispatch. Use trusted branches and protect release tags. It assumes an
x86-64 Linux runner labelled `docker`, a `dist/` output directory and
Forgejo Packages under the repository owner. Set `PACKAGES_TOKEN` to a
read-only package token. The install script pins development wheels by
version and SHA-256; update both for your own registry. Release jobs use
the automatic repository token with `fj` and require release write access.

The generator selects the 3.44 and 4.4 image lines within `requires-qgis`.
It detects Ruff configuration and tests under `tests/` and `integration/`
at generation time. Add plugin-specific dependencies to the setup script.
The build uploads one checked ZIP; each Desktop job verifies its digest
and runs the built-in lifecycle test twice in the same process. Publication
waits for all Desktop jobs and verifies the digest again without rebuilding.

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

For plugins that load forms at runtime, keep `.ui` files in the forms
section and disable Python generation:

```toml
[tool.qgsmith.forms]
files = ["src/maps/ui/**/*.ui"]
compile = false
```

The build copies each form at its package-relative path. By default,
`compile = true` generates Python modules.

For PyQt5 generation set `compiler = "pyuic5"` in `tool.qgsmith.forms`.
The compiler receives a temporary form with scoped Qt enum and flag values
such as `Qt::Orientation::Horizontal` converted to `Qt::Horizontal`.
The default `pyuic6` and runtime copies keep the original enum spelling.
For runtime loading on PyQt5, add `fix-ui = true` to `tool.qgsmith.forms`.
This opt-in setting adapts Qt enum and flag values in delivered `.ui` files,
including those selected by `compile = false` overrides. Editable installs
write these forms as generated files, so reinstall after editing the XML.
The default is `false`, which preserves the exact bytes of runtime forms.
Unlike the old `setup.py --fix-ui`, builds never rewrite the source form.

Use `forms.overrides` to process selected forms differently. Only inputs
listed in `files` are eligible. Patterns are relative to the project root.

```toml
[tool.qgsmith.forms]
files = ["src/maps/**/*.ui"]
filename = "ui_{stem}.py"
output = "generated"

[tool.qgsmith.forms.overrides]
"src/maps/main.ui" = { compile = false }
"src/maps/legacy/*.ui" = { filename = "{stem}.py" }
"src/maps/editor/*.ui" = { output = "generated/editor" }
```

Here `main.ui` keeps its package-relative path. The Python filename and
output directory apply to compiled forms. Rules can override `compile`,
`filename` and `output`. Matching rules combine regardless of order;
conflicting values for the same setting are an error. Unused patterns
produce a warning.

`forms list` and `resources list` show configured inputs, generated module
paths and build status. Status compares the build receipt with fingerprints
of the input contents and Qt tools. Changing timestamps alone does not make
an output stale. `forms check` and
`resources check` validate inputs and test compilation without publishing
files. `forms compile` and `resources compile` publish only their own
modules in the shared build directory. Pass configured `.ui` or `.qrc`
paths to restrict the operation. TOML resource collections are included
when no paths are specified.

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

`i18n list` reports configured languages, domains, catalogs and the state
of QM files in the shared build. `i18n remove LANGUAGE --dry-run` lists
affected source catalogs and their message counts. Use `--domain` to
restrict the removal. The command asks before deleting; unattended removal
requires `--yes`. Review explicit `files` and `languages` in `pyproject.toml`
afterward so a later update does not recreate a removed catalog. Generated
outputs are left to the build.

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
