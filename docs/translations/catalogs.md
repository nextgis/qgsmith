# Configuring catalogs

Paths in `pyproject.toml` are relative to the project root. Keep primary
catalogs inside the plugin package. Each combination of domain, language
and lookup mode needs one primary catalog.

## Add French to the German example

Change the existing `languages` entry to `languages = ["de", "fr"]` and run
`qgsmith i18n update --dry-run`. Expect a new `src/maps/i18n/fr.ts` and the
existing `de.ts`. Run `qgsmith i18n update` to write the files. Removing a
language from the list stops requiring it; existing files remain discoverable.

## Use an existing naming convention

If your plugin uses a prefix such as `maps_de.ts`, use the following table
in place of the minimal configuration. The `files` pattern tells qgsmith
where to find the catalogs and how to name a new one.

```toml
[tool.qgsmith.i18n]
source-language = "en"
languages = ["de", "fr"]
files = ["src/maps/i18n/maps_{language}.ts"]
locations = "relative"
```

`update` creates `maps_de.ts` and `maps_fr.ts` and retains extra languages.
`source-language` defaults to `en`. For missing TS or XLIFF attributes,
qgsmith uses the configured source language and infers the target from
`{language}`. With `*.ts`, `de.ts` needs a matching entry in `languages` to
infer `de`. A file named `app.ts` alone gives no reliable language. For XLIFF
keep all `file` elements consistent. Check the preview before filling gaps.

An explicit `source-language` must agree with the catalog before qgsmith
writes changes. Qt Linguist may expand `en` to `en_US`; qgsmith preserves
that spelling in the file and uses `en` for the configured source fallback.
An empty catalog glob is valid during `update` only if a planned new catalog
matches it. An unrelated new file cannot mask a typo in another pattern.

`tool.qgsmith.exclude-files` filters Python source paths for both packaging
and translation extraction. Paths are relative to the project root. For
example, `src/maps/**/generated.py` excludes `generated.py` directly in
`src/maps` and in its subdirectories. The `i18n.include` and `i18n.exclude`
filters affect extraction only. `i18n.files` selects catalogs independently.

TS locations may be `absolute` (line numbers), `relative` (Qt line deltas)
or `none`. Omitting the option preserves existing TS location conventions.
XLIFF stores paths in `file/@original` and location context groups.

With automatic lookup a TS may contain both text and ID keys. A message
with an ID and empty context uses ID lookup. In a named context qgsmith
consults the source ID index to distinguish runtime IDs from technical XML
identifiers. The label is independent of this decision. Automatic XLIFF
uses text lookup because its structural unit IDs need not be runtime IDs.

## Separate text and ID catalogs

Use this table **instead of** the previous one if translators maintain
separate files. Set `lookup` consistently on every group.

```toml
[tool.qgsmith.i18n]
languages = ["de", "fr"]
catalogs = [
    { lookup = "text", files = ["src/maps/i18n/{language}.ts"] },
    { lookup = "id", files = ["src/maps/ids/{language}.xlf"] },
]
```

For a single new catalog use `qgsmith i18n add de --lookup text` or
`qgsmith i18n add de --lookup id`. `add` never changes the configuration.
Use `-o PATH` if the filename cannot be derived. When a named ID entry
also matches an active text key, keep that text entry active in the separate
text catalog for the same domain and language.

## Independent components

For a library with its own `i18n/` directory, give it a domain. Start from
this configuration if the plugin and library use the default filenames:

```toml
[tool.qgsmith.i18n]
languages = ["de", "fr"]

[tool.qgsmith.i18n.domains.shared]
root = "src/maps/shared"
```

The plugin keeps `src/maps/i18n/de.ts`. The library gets its own
`src/maps/shared/i18n/de.ts`. The nearest root owns each source file. Set
`runtime = true` in `shared` only if the library must run independently.

For custom paths, replace the root configuration with explicit patterns:

```toml
[tool.qgsmith.i18n]
languages = ["de", "fr"]

[tool.qgsmith.i18n.domains.plugin]
include = ["src/maps/**"]
exclude = ["src/maps/shared/**"]
files = ["src/maps/i18n/{language}.ts"]

[tool.qgsmith.i18n.domains.shared]
include = ["src/maps/shared/**"]
files = ["src/maps/shared/i18n/{language}.ts"]
```

Each call site must belong to exactly one domain. A domain can override
`languages`. With `include`, give `runtime` an explicit directory such as
`"src/maps/shared/i18n"` if the library needs its own loader.

The main domain includes plugin metadata under `maps.metadata` by default.
With `root`, the main domain owns the plugin package root. With explicit
`include` patterns, the default owner is the domain named `plugin`. If no
such domain exists, set `metadata = true` in the intended domain. An explicit
owner takes precedence. To opt out, set `metadata = false` in the main domain.
Translated values go into `metadata.txt`. Use distinct Qt contexts for text keys loaded
at the same time: Qt does not take a domain argument when looking up text.

Next: [Updating and exchanging translations](exchange.md) · [Guide home](../index.md)
