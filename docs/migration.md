# Migrating an existing plugin

Before switching builds, check the differences for [pb_tool](compare/pb-tool.md)
or [qgis-plugin-ci](compare/qgis-plugin-ci.md). Keep your existing configuration
until you have compared the generated archive with a known good release.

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

## Extra metadata fields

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
