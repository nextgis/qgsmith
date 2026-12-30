# Qt Designer forms and resources

For plugins that load forms at runtime, keep `.ui` files in the forms
section and disable Python generation:

```toml
[tool.qgsmith.forms]
files = ["src/maps/ui/**/*.ui"]
compile = false
```

The build copies each form at its package-relative path. By default,
`compile = true` generates Python modules.

For PyQt5 generation set `compiler = "pyuic5"` in `tool.qgsmith.forms`.
The compiler receives a temporary form with scoped Qt enum and flag values
such as `Qt::Orientation::Horizontal` converted to `Qt::Horizontal`.
The default `pyuic6` and runtime copies keep the original enum spelling.
For runtime loading on PyQt5, add `fix-ui = true` to `tool.qgsmith.forms`.
This opt-in setting adapts Qt enum and flag values in delivered `.ui` files,
including those selected by `compile = false` overrides. Editable installs
write these forms as generated files, so reinstall after editing the XML.
The default is `false`, which preserves the exact bytes of runtime forms.
Unlike the old `setup.py --fix-ui`, builds never rewrite the source form.

Use `forms.overrides` to process selected forms differently. Only inputs
listed in `files` are eligible. Patterns are relative to the project root.

```toml
[tool.qgsmith.forms]
files = ["src/maps/**/*.ui"]
filename = "ui_{stem}.py"
output = "generated"

[tool.qgsmith.forms.overrides]
"src/maps/main.ui" = { compile = false }
"src/maps/legacy/*.ui" = { filename = "{stem}.py" }
"src/maps/editor/*.ui" = { output = "generated/editor" }
```

Here `main.ui` keeps its package-relative path. The Python filename and
output directory apply to compiled forms. Rules can override `compile`,
`filename` and `output`. Matching rules combine regardless of order;
conflicting values for the same setting are an error. Unused patterns
produce a warning.

`forms list` and `resources list` show configured inputs, generated module
paths and build status. Status compares the build receipt with fingerprints
of the input contents and Qt tools. Changing timestamps alone does not make
an output stale. `forms check` and
`resources check` validate inputs and test compilation without publishing
files. `forms compile` and `resources compile` publish only their own
modules in the shared build directory. Pass configured `.ui` or `.qrc`
paths to restrict the operation. TOML resource collections are included
when no paths are specified.
