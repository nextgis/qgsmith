# Translating QGIS plugins with qgsmith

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
