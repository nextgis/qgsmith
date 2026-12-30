# qgsmith

[PyPI](https://pypi.org/project/qgsmith/) · [Developer guide](https://github.com/nextgis/qgsmith/blob/master/docs/index.md) · [Report an issue](https://github.com/nextgis/qgsmith/issues)

**What would you add to QGIS?** A panel for browsing your team's data,
a new Processing algorithm, or a button that saves you ten clicks?

`qgsmith` is a command-line toolkit for building QGIS plugins in Python.
Start with a working example or bring a plugin you already maintain.
Use the same tools to run it in different versions of QGIS, translate its
interface and publish new releases.

**Built by [NextGIS](https://nextgis.com/), the team behind [QuickMapServices](https://plugins.qgis.org/plugins/quick_map_services/) — the [most downloaded plugin in the QGIS Plugin Repository](https://plugins.qgis.org/plugins/most_downloaded/).**

## Create your first QGIS plugin

With Python 3.10+ and [uv](https://docs.astral.sh/uv/), run:

```bash
uv tool install qgsmith
qgsmith project create maps --template dialog --layout src --no-input --no-setup
cd maps
qgsmith project check
qgsmith package build
```

In QGIS, open **Plugins → Manage and Install Plugins → Install from ZIP**
and select the file in `dist/`. Enable the plugin, then open its new entry
in the **Plugins** menu. That's your first dialog.

Open `src/maps/plugin.py` and replace the example label with the controls
your tool needs. For everyday development, [install an editable copy in a
separate QGIS profile](https://github.com/nextgis/qgsmith/blob/master/docs/profiles.md).

## Already maintaining a plugin?

Run `qgsmith project migrate --dry-run` in your plugin repository. Review
the proposed `pyproject.toml` settings before switching your build.

- [Compare with pb_tool](https://github.com/nextgis/qgsmith/blob/master/docs/compare/pb-tool.md) — file selection, Qt compilation and local deployment.
- [Compare with qgis-plugin-ci](https://github.com/nextgis/qgsmith/blob/master/docs/compare/qgis-plugin-ci.md) — versioning, translations and release automation.
- [Set up CI](https://github.com/nextgis/qgsmith/blob/master/docs/ci.md) — check that your plugin loads in QGIS Desktop with [pytest-qgsmith](https://github.com/nextgis/pytest-qgsmith) before publishing it.

## Debug your plugin

Use [QGIS DevTools](https://github.com/nextgis/qgis_devtools) to start a
`debugpy` server inside QGIS and attach VS Code to the running application.

## Why we built qgsmith

Since 2012, we've shared [more than 25 plugins](https://plugins.qgis.org/plugins/author/NextGIS/)
with the QGIS community. QuickMapServices alone has been downloaded over
**13 million times**. With `qgsmith`, we're sharing the tools we wish we'd had
when we built our first plugin.

## Community

💬 [Community forum](https://community.nextgis.com)

## Commercial support

Professional support, enterprise GIS solutions, and consulting services are available from the NextGIS team.

🌍 [NextGIS Website](https://nextgis.com)

✉️ [Contact us](https://nextgis.com/contact/)

## Contributing and license

[Contributing](https://github.com/nextgis/qgsmith/blob/master/docs/contributing.md) · [GPL-2.0-or-later](https://github.com/nextgis/qgsmith/blob/master/LICENSE)
