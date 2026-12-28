# Loading translations in QGIS

The [first translation](start.md) shows a complete `Plugin` class. This page
explains how to integrate the same loader into an existing plugin, change
languages and maintain the installed copy.

## Choose where the loader lives

Create one `Translations` instance in the plugin constructor and keep it in
`self._translations`. Qt needs the installed translators to stay alive while
the plugin is active. Creating the loader requires a running Qt application;
creating it at module import time can run too early.

By default, the loader looks for `i18n/catalogs.json` relative to the parent
of the runtime package. If the loader lives in a reusable library, pass
`root=plugin_root`, where `plugin_root` is a `pathlib.Path` pointing to the
installed plugin directory. One loader can manage all its domains.

| Lifecycle event | What to do | Why |
| --- | --- | --- |
| QGIS calls `initGui()` | Call `self._translations.load()` before creating actions. | Each caption uses the translators installed at lookup time. |
| The user changes language | Load the new selection and refresh visible controls. | Previously returned strings keep their old values. |
| QGIS calls `unload()` | Remove registered actions and call `self._translations.unload()`. | This removes the plugin's translators from the shared Qt application. |

## Switch languages while the plugin is active

`load()` reads the QGIS interface language. `interface_language()` retains
the region; when QGIS has no active translation it checks the profile override
and system locale. The C locale maps to English.

To preview Swiss German without changing the QGIS profile, call
`self._translations.load("de_CH")` from your plugin. The loader installs
source ID fallbacks, then `de`, then `de_CH`. A missing regional translation
can therefore use the German entry. Case and hyphen versus underscore do not
affect matching. With named domains, `load("de", domain="shared")` replaces
the entire previous selection with that domain.

For a Designer dialog, call `self._ui.retranslateUi(self)` on `LanguageChange`.
For a hand-built control, repeat the translation call and set its text again.
The first example creates its button once; disable and re-enable the plugin
after changing the interface language to recreate it.

## Check or upgrade the installed runtime

Use this after switching branches or upgrading qgsmith:

```bash
qgsmith i18n setup --check
```

This read-only check compares the installed files and version with the
runtime supplied by qgsmith. Exit code `1` means a copy is missing, outdated
or modified. It does not check the translations in `de.ts`.

- **Missing:** run `qgsmith i18n setup` to install the configured copies.
- **Outdated:** run `qgsmith i18n setup --update --dry-run` to preview file
  replacements. Remove `--dry-run` to apply the upgrade, then rerun the check.
- **Modified:** inspect the changes in version control before updating.
  qgsmith refuses to overwrite locally modified or unmanaged files.

Rebuild the plugin so the loader, manifest and QM files are installed together.

## Recover from failure

The loader validates the manifest and selected catalogs before replacing
translators. A valid empty selection clears the old installation. If Qt refuses
installation, the loader attempts to reinstall the previous translators.
Restoration can itself fail. Repeated `unload()` calls are safe.

| Failure | Check |
| --- | --- |
| `OSError` | The installed manifest, source QM paths and permissions |
| `ValueError` | Domain spelling, manifest version, required IDs and source QM checksums |
| `RuntimeError` | Qt application lifetime and translator installation or restoration |

See the [runtime API](api.rst) for signatures and exception details.

Next: [Checking a release](release.md) · [Guide home](../index.md)
