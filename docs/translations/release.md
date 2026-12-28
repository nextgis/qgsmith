# Checking a release

## Decide what should block a release

`check --strict` reports stale catalogs, including location changes. An
unfinished translation alone does not make a catalog stale. `check --release`
checks the whole project and compiles in temporary storage. To require a
minimum proportion of finished, nonempty translations, add this optional
table to `pyproject.toml`:

```toml
[tool.qgsmith.i18n.release.coverage]
de = 100
fr = 85
```

Each listed language needs a catalog. Missing entries count against coverage.
Source-language fallback does not count as a finished translation. Even with
no thresholds, all active lookup modes must be covered.

## Build and inspect the ZIP

Run the translation checks before creating the archive:

```bash
qgsmith i18n check --strict --release
```

`--strict` catches changes you have not applied to your catalogs. `--release`
checks the complete project, including coverage and ID fallbacks. If the
catalog is stale, review `qgsmith i18n update --dry-run` before updating it.
If coverage is too low, finish the outstanding entries in Linguist.

To inspect the compiled files without building a ZIP, run `qgsmith i18n compile`.
It writes QMs and the manifest under `build/maps/` for the example plugin.
Skip this step if you only need the archive.

Run `qgsmith package build` to compile translations and build a ZIP under `dist/`.
To validate that exact ZIP, pass its path to `qgsmith package check`, for example:

```bash
qgsmith package check dist/maps-0.1.0.zip
```

This runs the plugin checks, including a comparison of
packaged translations with a fresh build. Use the same checkout and Qt
toolchain. The broader checks can require additional tools and project metadata.

For a mixed `de.ts`, look for `de.qm` and `de_id.qm` in the staged plugin,
plus a source-language ID QM and `i18n/catalogs.json`. The manifest records
installation order, domains, locales, required IDs and source checksums.
Install the ZIP in a clean QGIS profile. Try a finished text entry, an ID,
an unfinished translation and a language switch. Unload the plugin and check
that its translations disappear.

## Diagnose a missing translation

| Symptom | Action |
| --- | --- |
| Missing from `extract` | Check source filters, literal arguments, wrapper signatures and the context inferred for `self.tr()` (`I18N002`). |
| Dynamic value (`I18N003`) | Mark literal values at their definitions before indexing a collection. |
| Placeholder or plural error (`I18N007`) | Compare every translated form with the original and restore missing fields. |
| ID form warning (`I18N008`) | Inspect the generated lookup call or test the dynamic UI loader. |
| Stale catalog (`I18N012`) | Review `update --dry-run`, update and rerun the strict check. |
| Missing lookup mode (`I18N016`) | Use automatic TS lookup or supply the missing catalog for that domain and locale. |
| Text remains in English | Check the finished status, exact context, disambiguation and the active QGIS locale. |
| A raw ID appears | Check its original, the source QM and the time at which `load()` runs. |

For CI, add `-f json` to the translation check to request machine-readable
output: `qgsmith i18n check --strict --release -f json`. Read the report
from stdout and check the exit code: `0` for success, `1` for failed checks
or incomplete analysis, `2` for invalid command arguments.

[Guide home](../index.md) · [Updating and exchanging translations](exchange.md)
