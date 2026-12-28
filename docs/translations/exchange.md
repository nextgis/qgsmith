# Updating and exchanging translations

## Update a catalog after a source change

Suppose you added a second button. Run `qgsmith i18n update --dry-run` to
compare your sources with the catalogs. Check the proposed actions:

| Preview | What to review |
| --- | --- |
| `added` | Does the new caption have the expected context? |
| `vanished` | Did you remove the call, rename its context or accidentally exclude its file? |
| `restored` or `changed` | Does the previous translation still match the current meaning? |
| `unchanged` | No new translation is needed. Locations or hints may still need refreshing. |

When the preview looks right, close Linguist and run `qgsmith i18n update`.
It writes changes to the primary catalogs and retains translations of vanished
entries. Use `qgsmith i18n stats` to see which languages still need work.

To update German only, use `qgsmith i18n update -l de`. Add `-d shared` to
restrict changes to that named domain. Repeat a filter to select multiple
values. Filters limit output and writes; the project index and other catalog
files can still be checked for conflicts.

## Find out why a string is missing

```bash
qgsmith i18n extract
```

This reads Python and Designer sources without importing the plugin or
reading translation catalogs. For the [toolbar example](start.md), look for
`MapsToolbar: Zoom to full extent` and the path to `plugin.py`. If the key is
absent, check the selected files, translation call and diagnostics. If it is
present, check the catalog language, domain and lookup mode.

For a script or CI job, `qgsmith i18n extract -f json` requests the same
analysis as machine-readable JSON on stdout. Inspect `messages` for the
extracted keys and `diagnostics` for problems. A false `complete` means the
result is partial. Fix the reported issues before removing old translations.

## Instructions for translators

Open the TS in Qt Linguist. Read the context and developer hint before
translating. Keep the original, ID, disambiguation and labels unchanged.
Preserve placeholders such as `%n` and `{folder}`, HTML tags, line breaks and
keyboard mnemonics. Fill every plural form requested by Linguist. Mark a
message finished only after review. Draft text stays in TS and is excluded
from the target QM. Return the file under its original name.

## Exchange a copy

Keep exchanges outside the catalog paths so qgsmith cannot mistake a returned
copy for another primary catalog.

### Send one file

```bash
qgsmith i18n convert src/maps/i18n/de.ts review.ts
```

This exports a copy named `review.ts`. Send that copy to the translator.
When it comes back, preview the changes to the primary file:

```bash
qgsmith i18n merge src/maps/i18n/de.ts review.ts --dry-run
```

The **first argument is the file to update**. Review the counts of changed
translations, statuses and comments. If they match the expected edits, run
`qgsmith i18n merge src/maps/i18n/de.ts review.ts` to apply them. The returned
copy remains untouched.

### Send several catalogs together

```bash
qgsmith i18n convert --to ts -o exchange -l de
```

`--to ts` chooses the exported format. `-o exchange` sets the output directory;
`-l de` selects German across domains. Omit the language filter to export all
languages. For the first example, the file is `exchange/@default/text/de.ts`.
Preserve the `DOMAIN/LOOKUP/locale.ext` layout, including `mixed` for a mixed TS.
Save outstanding work before using `--force` to replace an earlier export.

Place the reviewed copies back in the same directories. Run
`qgsmith i18n merge exchange --dry-run` to check the matches. Missing returns
are listed; two formats for one destination are ambiguous. Resolve conflicts,
then run `qgsmith i18n merge exchange` to write the accepted changes.
[Check the release](release.md) before packaging.

### Choose an exchange format

Prefer the primary format for a round trip. Same-format TS and XLIFF exports
copy the original bytes. For standalone ID catalogs specify `--lookup id`.
Different IDs with identical originals are distinct keys. On conflict, check
the language, domain, ID, label and original before editing a translation.

For a translation service, test a small export and reimport before uploading
the entire project. PO requires UTF-8, Qt contexts, intact `ts-id` values and
matching plural headers. POT is export-only. Conversion uses `lconvert` and
can reject metadata it cannot preserve, including PO comments or flags and
explicit XLIFF target states. Keep the primary file and resolve the conflict
there if a round trip fails.

## Remove inactive entries permanently

By default, old translations remain available if a key returns. To see which
entries would be permanently deleted, run:

```bash
qgsmith i18n update --no-obsolete --dry-run
```

This includes entries that would become inactive in the current update.
Run `qgsmith i18n update --no-obsolete` in a terminal to confirm the deletion.

Review every removal before confirming. For automation obtain
`confirm_removal` from the JSON preview and pass `--confirm-removal TOKEN`
with the same selection. Repeat the preview if the files change. Close other
editors: each replacement is atomic, but earlier files may already have
changed if a later write fails. Inspect the reported paths and version control
diff before retrying.

Next: [Loading translations in QGIS](runtime.md) · [Guide home](../index.md)
