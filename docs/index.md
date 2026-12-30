# QGIS plugin development with qgsmith

**New plugin:** [Install qgsmith and build a ZIP](start.md). The minimal
example needs Python 3.10+ and works without a QGIS installation.

**Existing plugin:** [Preview a migration](migration.md). To decide whether
to switch, compare qgsmith with [pb_tool](compare/pb-tool.md) or
[qgis-plugin-ci](compare/qgis-plugin-ci.md).

## From local development to release

| Task | Guide |
| --- | --- |
| Choose a QGIS installation and try an editable plugin | [Installations and profiles](profiles.md) |
| Compile `.ui` and `.qrc` files or load forms at runtime | [Forms and resources](forms.md) |
| Configure the editor, hooks and command output | [Development tools](tools.md) |
| Test a ZIP in QGIS Desktop | [CI workflows](ci.md) and [pytest-qgsmith](https://github.com/nextgis/pytest-qgsmith/blob/main/GUIDE.md) |
| Check the archive, prepare release notes and publish | [Packaging and releases](releases.md) |
| Work on qgsmith itself | [Contributing](contributing.md) |

```{toctree}
:maxdepth: 1
:hidden:

start
migration
profiles
forms
tools
ci
releases
contributing
```

```{toctree}
:caption: Comparisons
:maxdepth: 1
:hidden:

compare/pb-tool
compare/qgis-plugin-ci
```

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
