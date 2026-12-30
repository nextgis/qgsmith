# Building and publishing a plugin ZIP

From the plugin project, build and check a ZIP before uploading it:

```bash
qgsmith project check
qgsmith package build --release --check
```

Inspect the path printed by the build. Pass that same ZIP to `package publish`
when you are ready to release it.

## Build outputs and cleanup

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

## Preview publication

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

## Versioned release notes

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

## Forgejo releases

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
