# Translation reference

## Plugin metadata

The main domain includes `display-name`, `description`, `about`, `changelog`
and project `keywords` in its UI text catalogs by default. Set `metadata = false`
to opt out. ID-only projects and projects without configured catalogs do not
enable metadata automatically. `i18n update` uses the reserved context
`<project.name>.metadata` and the field key as disambiguation. At build time,
finished translations matching the current source go into `metadata.txt`.
The reserved context is omitted from the plugin's QM. Inline values take
precedence. Configure localized links (Homepage, Repository, Issues) in the
`[tool.qgsmith.urls.<locale>]` table. They are excluded from translation catalogs.
`Documentation` and `Video` in `[project.urls]` and localized URL tables
become `user_guide` and `video`. Plugins can read them with
`qgis.utils.pluginMetadata` using the localized key.

## Migrating older projects

When migrating, move `[tool.qgsmith.translations]` to `[tool.qgsmith.i18n]`.
Remove `metadata-files` and transfer existing metadata
entries to the corresponding UI catalogs before updating. Include the package
path in `icon` (e.g. `src/my_plugin/assets/icon.svg`). Rename `ts-files` to `files` and merge
any text `xliff-files` patterns into that list. For `id-files`, use the
explicit catalog groups below. Old settings are rejected.

## Labels in Linguist

Use `#@ <package>.<class>` above an ID call or `label="File"` on an ID-based
Designer `ui` element to group messages in Qt Linguist. Define the label once
per ID. Python labels also accept `<context>`, `<file>` and `<module>`.
`<module>` is the full import name; `<package>` is its containing package.
In `__init__.py` both expand to the package name. `check --strict` detects label
changes. Use TS for lossless exchange of labeled messages.

On the first update, qgsmith preserves labels entered directly in TS when
the source supplies no label. Once the source supplies one, qgsmith records
its origin in `extra-qgsmith-source-label`. Removing the source annotation
then removes that label. Review label changes with `i18n update --dry-run`.

## Mixed text and ID lookup


```toml
[tool.qgsmith.i18n]
catalogs = [
    { lookup = "text", files = ["src/my_plugin/i18n/*.ts"] },
    { lookup = "id", files = ["src/my_plugin/ids/*.xlf"] },
]
```

The default source language is English. Use `source-language` in the same
section for another language. The two paths distinguish lookup modes;
either mode can use TS or XLIFF.

### Maintain catalogs

For a fresh mixed project, create both catalogs.
Skip the first `add` if you already created the text catalog. Each configured
pattern must match at least one file unless `update` can create the declared
languages. `update` fills missing TS and XLIFF language attributes from the
source language and a filename template such as `app_{language}.ts`.
With `*.ts` or `*.xlf`, a missing target language can be inferred from
`de.ts` or `de.xlf` only if `languages` includes `de`.
Preview changes with `update --dry-run`. Ambiguous targets block writes.

```bash
mkdir -p src/my_plugin/i18n src/my_plugin/ids
qgsmith i18n add de --lookup text
qgsmith i18n add de --lookup id
qgsmith i18n stats -f json
qgsmith i18n update --dry-run
qgsmith i18n update
```

1. `mkdir -p` creates both destination directories. `add` expects them to exist.
2. `add de --lookup text` creates `i18n/de.ts` for text keys. The second
   `add` uses `--lookup id` to create `ids/de.xlf` for runtime IDs.
3. `stats -f json` prints a machine-readable progress report for both files.
   For an interactive table, omit `-f json`.
4. `update --dry-run` previews changes in both catalogs. Review the paths
   and keys before running `update` to write the changes.

`stats` counts `Finished` by catalog status. `Progress` counts active entries
with finished status and a nonempty translation for every form.

## Annotations and custom functions


Only add rules for wrappers that extraction cannot resolve. For example:

```toml
[[tool.qgsmith.i18n.functions]]
name = "my_plugin.dialog.ImportDialog._translate"
context = "Importer"

[[tool.qgsmith.i18n.functions]]
name = "my_plugin.utils.translate"
context-argument = 0
```

`source-argument` defaults to 0 with a fixed context and 1 with
`context-argument = 0`. Specify it explicitly for other signatures.
Positions start at zero and exclude `self`.
For a custom ID lookup use `id-argument = 0` with an optional `count-argument`
or `numerus = true`. `disambiguation-argument` selects a text lookup qualifier.
When qgsmith can infer a wrapper's lookup behavior, explicit rules must
agree with it. Omit `numerus` to retain the inferred plural behavior.
`#= identifier` and `#~ field value` supply a technical TS ID and an extra
field. Conflicting metadata blocks the update.

### ID functions and source annotations

Plugins and libraries can implement `qtTrId`, `QT_TRID_NOOP` and
`QT_TRID_N_NOOP` themselves. qgsmith recognizes these Qt names in local
functions and imports, including aliases, without importing the library or
requiring the binding to export them. Keep Qt's argument order. Use an
explicit function rule for another name or signature.

Ordinary `tr()` and `qtTranslate()` calls already contain the source text.
For ID lookup, supply the original once per ID and domain. A matching
Designer `idbasedtr="true"` string can provide it for Python references.
For Python-only IDs, `#%` is a qgsmith convention inspired by Qt's `//%` in C++.
Other Python extractors may omit the ID or leave its source empty.
Use `#:` for translator hints and `#% "Original text"` for the source of a
`qtTrId` call, immediately above the call. Consecutive `#:` lines form a
single hint. Use a bare `#:` for a blank line inside the hint. A physical
blank line ends the annotation block. Hints and `#~` values keep literal
backslashes. Quoted `#%` fragments use Python string escapes and concatenate
without an implicit separator. Put annotated calls on separate lines.
Verify ID support in the runtime
binding and UI loader separately. Inherited methods are analyzed against
classes visible in the selected sources; external subclasses are unknown.

## PO and XLIFF constraints

Exchange uses Qt Linguist `lconvert` and UTF-8 PO files with Qt contexts,
language headers and matching plural rules. Keep `msgctxt`, `ts-id` and the
plural header intact. Import checks `msgid_plural` against the primary
catalog's source, or its explicit `extra-po-msgid_plural` in TS. A changed
or empty plural source blocks import. Each plural entry needs one `msgstr[i]` per
language form in ascending order starting at zero. Missing, duplicate, extra
or reordered indices stop import before `lconvert` runs. Export checks the
generated PO before converting it back, including empty plural slots.
Keep comment markers at the start of the line. qgsmith preserves line breaks
in translator and developer comments, including blank lines. It checks source
references and technical `ts-id` values against the original catalog.
Direct PO export to TS or XLIFF uses the validated PO model, including
restored line breaks in developer comments.
`fuzzy` maps to
unfinished. PO translator comments (`# `) update TS `translatorcomment` or
XLIFF `note from="translator"`, including notes on plural groups. Developer
comments (`#.`) stay under source control. Restore missing translator comments
before import; resolve multiple, marked-up or per-form notes in the primary
catalog first. Avoid leading or trailing whitespace in PO comment text:
`lconvert` trims it, so import rejects those lines. The supported PO profile
uses Qt's header and record ordering, with `fuzzy` and `qt-format` flags.
Import checks the original PO against a fresh export, allowing line wrapping
and CRLF. Unknown flags, header extensions, header comments and changes to
source references or developer notes block import.
POT retains source locations, comments
and language-specific plural slots, leaving translations empty and unfinished.
Inactive entries and length variants block POT export. TS and XLIFF
can also be exported to each other. Unsupported extensions, inline markup
and changes detected on a round trip block conversion.

## Compilation and fallback

`compile` stages QMs and `i18n/catalogs.json` under `build/PROJECT` by default.
Filtered builds use `selections/DOMAIN/LANGUAGE` under the staging root, with
`@all` for an omitted filter. The full manifest stays intact.
Compilation needs `lrelease` and `lconvert`. `i18n compile`, `pack` and
`install` exclude unfinished translations from target QMs, even when a
draft contains text. Qt tries the remaining translators and falls back to
the source text for a text key. Drafts remain in the original catalog.
For example, a finished `Open` (verb) cannot supply the translation of an
unfinished `Open` (state). This also applies when the source code uses a
qualified key that is missing, vanished or obsolete in the catalog.
If a finished translation without a qualifier
would override that fallback, compilation stops. Qualify the default meaning
in both the call and the catalog, or finish the missing translation.

qgsmith checks TS `numerus`
markup and the number of translations before releasing a QM. For languages
with one form, Qt can produce identical QM bytes for ordinary and plural
messages. The verifier allows Qt's reconstruction of `numerus` from `%n`
in the lookup key when the translation matches exactly.

`pack` and `install` compare sources with configured catalogs just like
`i18n compile`. Switching a call between singular and plural while keeping
the same translation key blocks delivery until the catalog agrees. An empty
or dynamic translation ID also blocks delivery. The source-language QM includes
IDs found in plugin sources even before the first catalog update. Supply the
original with `#%` in Python or the source string in Designer. Check `I18N008`
before using ID-based forms: `pyuic6` 6.12.2 generated text lookup for a form
where Qt's C++ `uic` generated `qtTrId`. Use `qgsmith forms compile` for
generated Python modules or verify your dynamic loader's output.
Missing originals
or conflicts with active ID entries block delivery. Reconcile stale catalogs
with `i18n update` before rebuilding. For mixed projects, `pack` and
`install` include separate text and ID QMs, an original-language ID catalog
and `i18n/catalogs.json`. The ID QM uses an empty context and the ID as the
lookup string. With `setup`, the root package owns one loader for all domains.
The manifest is now an object with `version: 1` and a `catalogs` array.
Rebuild old array-only manifests and update the loader together. The loader
rejects unknown versions before unloading any translators. See
[Loading translations in QGIS](runtime.md).
