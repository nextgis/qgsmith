# qgsmith vs pb_tool

Keep [pb_tool 3.6.0](https://pypi.org/project/pb-tool/3.6.0/) if your team
relies on an explicit list of Python files, a Sphinx build and `pbt deploy`
to a known plugin directory. Try qgsmith if you regularly switch between QGIS
installations or want to test changes without touching your everyday profile.

## What changes in a local build?

| Task | pb_tool | qgsmith |
| --- | --- | --- |
| Describe the plugin | `metadata.txt` plus `pb_tool.cfg` | Project metadata and build settings in `pyproject.toml`; the build generates `metadata.txt` |
| Add a Python module | Update the Python file list | Python modules under the source root are discovered recursively; review exclusions |
| Prepare Qt files | Compile configured forms and resources with `pbt` | Compile `.ui` and `.qrc` inputs, or keep selected forms for runtime loading with [overrides](../forms.md) |
| Try an edit | Deploy to the configured plugin directory | Select a [project profile](../profiles.md), install with `qgsmith plugin install --editable` and rebuild generated files with `qgsmith project watch --no-reload` |
| Ship documentation | Build Sphinx documentation with pb_tool | Keep a separate Sphinx step and include the generated files explicitly |

For example, if `scratch.py` sits beside `plugin.py` but is absent from
your pb_tool file list, recursive discovery can add it to the ZIP. Move it
outside the plugin source root or exclude it before publishing.

## Compare the two archives

Save a ZIP from your current build. On a working branch, run:

```bash
qgsmith project migrate --from pb_tool --dry-run
qgsmith project migrate --from pb_tool
qgsmith project check
qgsmith package build
```

Decline cleanup while comparing builds. The importer reads the package name,
forms, resources, extras, exclusions and translation catalogs alongside
`metadata.txt`. Check the top-level directory, Python modules, compiled forms,
icons, `.qm` files and help pages in both ZIPs. Open a dialog in QGIS to
check resource paths and imports before retiring `pbt deploy`.

[Migration options](../migration.md) · [pb_tool documentation](https://jonah-sullivan.github.io/plugin_build_tool/)
