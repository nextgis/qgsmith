# Your first translation

Build a small QGIS plugin with a toolbar button that zooms to all visible
layers. The same ZIP will show **Zoom to full extent** in English and
**Auf volle Ausdehnung zoomen** in German. You will also translate the plugin
description that QGIS displays before the plugin runs.

You need qgsmith on Python 3.10 or later, Qt Linguist to edit translations,
`lrelease` and `lconvert` on `PATH` to build the plugin, and QGIS to try it.

## 1. Start with a working project layout

From a directory where you can create a new `maps` folder, run:

```bash
qgsmith project create maps --layout src --no-setup
cd maps
```

`create` writes a plugin skeleton and `pyproject.toml`. `--layout src` puts
its Python package in `src/maps/`. `--no-setup` skips local QGIS profile,
virtual environment and editor configuration. Run the remaining commands
from the directory containing `pyproject.toml`.

For an existing project, skip creation. Adapt the paths and integrate the
methods below into your plugin instead of replacing its implementation.

Add this table at the end of `pyproject.toml`:

```toml
[tool.qgsmith.i18n]
languages = ["de"]
```

This asks qgsmith to maintain a German catalog. English is the default source
language. Adding another language later only requires adding its code to the
list and repeating the catalog update.

## 2. Install the loader and add the button

```bash
qgsmith i18n setup
```

`setup` copies the Python code that loads translations into `src/maps/i18n/`.
Keep the generated modules and `.qgsmith-runtime.json` in version control.
The receipt lets qgsmith detect local changes during upgrades. QGIS users
only need the packaged plugin. Run setup once per project; see
[maintaining the loader](runtime.md) for checks and upgrades.

In the new project, replace `src/maps/plugin.py` with the following code.
The generated `classFactory` in `src/maps/__init__.py` already creates `Plugin`.

```python
from qgis.gui import QgisInterface
from qgis.PyQt.QtWidgets import QToolButton

from .i18n import Translations, qtTranslate


class Plugin:
    def __init__(self, iface: QgisInterface) -> None:
        self._iface = iface
        self._translations = Translations()
        self._action = None

    def initGui(self) -> None:
        self._translations.load()
        button = QToolButton(self._iface.mainWindow())
        #: Zoom the map to show all visible layers.
        button.setText(qtTranslate("MapsToolbar", "Zoom to full extent"))
        button.clicked.connect(self._iface.mapCanvas().zoomToFullExtent)
        self._action = self._iface.addToolBarWidget(button)

    def unload(self) -> None:
        if self._action is not None:
            self._iface.removeToolBarIcon(self._action)
            self._action = None
        self._translations.unload()
```

`MapsToolbar` is the translation context. Qt looks up the caption using this
context and the exact English string. The `#:` comment gives the translator
extra context without changing the key. Load translations **before** setting
the caption: Qt returns a string at the time of the call.

QGIS owns the button once it is on the toolbar. The plugin keeps the action
returned by `addToolBarWidget` so it can remove the button on unload.

## 3. Create the editable German catalog

```bash
qgsmith i18n update --dry-run
```

The preview compares Python and Designer sources with existing catalogs
without writing files. Look for `MapsToolbar: Zoom to full extent` among the
additions. You should also see entries for `maps.metadata`. If the caption
is missing, [inspect the extracted keys](exchange.md) before continuing.

```bash
qgsmith i18n update
```

This writes `src/maps/i18n/de.ts`. Keep this editable XML file in version
control. Repeat the preview and update whenever the source strings change.

To permanently remove inactive entries, preview with
`qgsmith i18n update --no-obsolete --dry-run`. After reviewing the entries,
run the printed `After review:` command. Its approval token is valid only
for the selected project and reviewed catalog batch.

## 4. Translate two entries in Qt Linguist

1. Open `src/maps/i18n/de.ts` in Qt Linguist.
2. Select **MapsToolbar**, then **Zoom to full extent**. Enter
   **Auf volle Ausdehnung zoomen** and mark the entry as finished.
3. Select **maps.metadata**. Find the entry with the comment `description`
   (`QGIS plugin maps` in the generated project). Enter **Kartenwerkzeuge für QGIS**
   and mark it as finished too.
4. Save the file and close Linguist. You can leave the other entries unfinished.

```bash
qgsmith i18n stats
```

In the freshly generated project you should see these counts:

| Catalog | Total | Finished | Unfinished | Progress |
| --- | ---: | ---: | ---: | ---: |
| `src/maps/i18n/de.ts` | 4 | 2 | 2 | 50.0% |

The two remaining entries are the plugin name and the About text. You can
finish them later. A draft can contain text and still be excluded from the build.

## 5. Build and try the plugin

```bash
qgsmith package build
```

`pack` checks the translations, compiles the button caption into a binary
Qt catalog (`.qm`) and writes the German description into `metadata.txt`.
It puts both in `dist/maps-0.1.0.zip`. No separate compilation step is needed.
To verify the metadata, open `maps/metadata.txt` inside the ZIP and look for
`description[de]=Kartenwerkzeuge für QGIS`.

In a test QGIS profile, select German as the interface language and restart
QGIS. Use **Plugins → Manage and Install Plugins → Install from ZIP** to
install the archive. Enable `maps` and show the Plugins toolbar. With a
visible layer loaded, zoom in, then click **Auf volle Ausdehnung zoomen**.
The canvas should show the full layer extent. Disable the plugin and check
that the button disappears.

If the button still shows English, check the finished status in Linguist,
rebuild the ZIP and reinstall it. See [Checking a release](release.md) for
other causes.

Next: [Writing translatable code](messages.md) · [Guide home](../index.md)
