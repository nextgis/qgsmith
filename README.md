# qgsmith

**Build and ship Python plugins for QGIS.** Use `qgsmith` to start a new
plugin, run it in a separate QGIS profile and package it for distribution.
Already maintaining a plugin? Preview a migration from `metadata.txt`,
`pb_tool` or `qgis-plugin-ci` without changing your files.

[Developer guide](https://github.com/nextgis/qgsmith/blob/master/docs/index.md) · [Report an issue](https://github.com/nextgis/qgsmith/issues) · [NextGIS community](https://community.nextgis.com)

## Build your first ZIP

With Python 3.10+, Git and [uv](https://docs.astral.sh/uv/), run:

```bash
uv tool install git+https://github.com/nextgis/qgsmith.git
qgsmith project create maps --template minimal --layout src --no-input --no-setup
cd maps
qgsmith project check
qgsmith package build
```

Open `src/maps/` to edit the plugin. The installable ZIP is in `dist/`.
This example works without QGIS. To try the plugin in Desktop, follow
[Run QGIS in an isolated profile](https://github.com/nextgis/qgsmith/blob/master/docs/profiles.md).

## Bringing an existing plugin?

Run `qgsmith project migrate --dry-run` in your plugin repository. Review
the proposed `pyproject.toml` settings before switching your build.

- [Compare with pb_tool](https://github.com/nextgis/qgsmith/blob/master/docs/compare/pb-tool.md) — file selection, Qt compilation and local deployment.
- [Compare with qgis-plugin-ci](https://github.com/nextgis/qgsmith/blob/master/docs/compare/qgis-plugin-ci.md) — versioning, translations and release automation.
- [Set up CI](https://github.com/nextgis/qgsmith/blob/master/docs/ci.md) — test the ZIP in QGIS Desktop with [pytest-qgsmith](https://github.com/nextgis/pytest-qgsmith) before publishing it.

## About NextGIS

[NextGIS](https://nextgis.com/) has worked on QGIS plugins for over a decade.
The [QGIS 3.44 plugin catalog](https://plugins.qgis.org/plugins/plugins.xml?qgis=3.44)
lists 26 plugins with NextGIS repositories, with entries dating back to 2012.

[Contributing](https://github.com/nextgis/qgsmith/blob/master/docs/contributing.md) · [GPL-2.0-or-later](https://github.com/nextgis/qgsmith/blob/master/LICENSE)
