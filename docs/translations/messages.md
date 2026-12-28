# Writing translatable code

## Choose a lookup key

Qt text lookup uses the context, original string and optional disambiguation.
Changing any of them creates a different key. Use a stable, plugin-specific
context when two components might display the same word differently.

```python
from .i18n import qtTranslate


def open_labels() -> tuple[str, str]:
    command = qtTranslate("MapsActions", "Open", "verb")
    state = qtTranslate("MapsActions", "Open", "state")
    return command, state
```

In German the command can be **Öffnen** while the state is **Offen**. The
third argument distinguishes the two entries even though the English source
and context are identical. Call `open_labels()` after loading the translators.

Inside a `QObject` subclass, `self.tr("Open")` uses Qt's class context.
`qtTr(self, "Open")` delegates to that instance. For inherited methods,
check the context against the actual subclass or use `qtTranslate` explicitly.

Use an ID when wording may change while the meaning stays the same. Supply
the original once in the domain, either in Designer or directly above the
Python call. Keep IDs unique across the plugin and its libraries.

```python
from .i18n import qtTrId


def saved(count, folder):
    #: Notification after a successful export.
    #@ Export
    #% "Saved %n file(s) in {folder}"
    return qtTrId("maps.export.saved", n=count, folder=folder)
```

In Linguist, enter `%n Datei in {folder} gespeichert` for the singular and
`%n Dateien in {folder} gespeichert` for the plural. Calling `saved(2, "Berlin")`
with German loaded should return `2 Dateien in Berlin gespeichert`.

`#%` is qgsmith's Python convention. Keep the comment block adjacent to the
call. `#@` groups entries in Linguist. Changing the label preserves the key.
`#=` assigns a technical XML identifier to a text message; `#~ field value`
adds metadata. Keep technical identifiers distinct from runtime IDs.

Qt selects the plural form and substitutes `%n` or `%Ln`. With named
arguments the runtime then calls `str.format(**kwargs)`. Preserve field names
and conversions in every translation. Without named arguments braces are
literal. The runtime leaves `%1` and `%L1` untouched. Reserve `obj`, `context`,
`source`, `disambiguation`, `n` and `id` for the helper signatures.

## Translate values when displayed

Mark the literals where a dictionary is defined. The marker returns its
input; the lookup happens after the user selects an entry.

```python
from .i18n import QT_TRANSLATE_NOOP, qtTranslate

FORMATS = {
    "zip": QT_TRANSLATE_NOOP("MapsExport", "ZIP archives (*.zip)"),
    "pdf": QT_TRANSLATE_NOOP("MapsExport", "PDF documents (*.pdf)"),
}


def format_caption(key):
    return qtTranslate("MapsExport", FORMATS[key])
```

For deferred IDs use `QT_TRID_NOOP` or `QT_TRID_N_NOOP`. qgsmith recognizes
the standard names in libraries as well. It cannot infer arbitrary dictionary
mutations. If extraction misses a custom wrapper, declare its signature:

```toml
[[tool.qgsmith.i18n.functions]]
name = "maps.utils.caption"
context-argument = 0
source-argument = 1
```

Positions start at zero and exclude `self`. A fixed `context` can replace
`context-argument`. For an ID wrapper use `id-argument` instead of a text
signature. Run `qgsmith i18n extract` and check that each call appears under
the expected context. For scripted checks, `-f json` puts the keys and source
locations in the `messages` array.

## Qt Designer

Keep the `.ui` file as the source. For an ID form set `idbasedtr="true"`
on the `ui` element and give each translatable string a stable `id`.
The form can supply the original for Python calls using the same ID.

```toml
[tool.qgsmith.forms]
files = ["src/maps/**/*.ui"]
compiler = "pyuic6"
```

Patterns are relative to `pyproject.toml`. By default, `settings.ui` becomes
`ui_settings.py` in the same relative directory in the built plugin. Set
`filename` to customize the name and `output = "generated"` to put all
selected modules directly under `generated/` in the built plugin.

Choose `pyuic5` for Qt 5. Run `qgsmith forms compile` and inspect the generated
`retranslateUi()` in `build/maps/`. An ID form needs calls to `qtTrId` and
the installed runtime. If you load forms dynamically, verify the loader in
your target QGIS version. `I18N008` flags this integration requirement.

Next: [Configuring catalogs](catalogs.md) · [Guide home](../index.md)
