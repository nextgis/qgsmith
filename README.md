# qgsmith

`qgsmith` is a command-line tool for developing, packaging and publishing
QGIS plugins in Python. Create a PyQGIS plugin or migrate an existing project,
run it in an isolated QGIS profile, then build and validate a release ZIP.

[Quick start](#starting-a-new-plugin) · [Documentation](https://github.com/nextgis/qgsmith/blob/master/docs/index.md) · [Issue tracker](https://github.com/nextgis/qgsmith/issues)

## Features

- Start from a minimal plugin, Processing provider, dock or dialog template.
- [Migrate an existing plugin](#migrating-an-existing-plugin) from `metadata.txt`, pb_tool or qgis-plugin-ci.
- Discover QGIS and NextGIS installations, including Flatpak, and select one per project.
- Compile Qt Designer forms and resources, manage translations and rebuild on changes.
- Configure development tools, check plugin archives and publish releases.
- Generate CI workflows for Forgejo Actions, GitHub Actions and GitLab CI.

## Requirements

- Python `>= 3.10`
- QGIS with PyQGIS to run plugins, inspect runtimes or preview forms.
  You can create and package the minimal example below without QGIS.

## Install

Install directly from GitHub with [uv](https://docs.astral.sh/uv/) and Git:

```bash
uv tool install git+https://github.com/nextgis/qgsmith.git
qgsmith --help
```

### From source with `uv`

```bash
git clone https://github.com/nextgis/qgsmith.git
cd qgsmith
uv sync
uv run qgsmith --help
```

### Install as a CLI tool

From the cloned repository, install `qgsmith` on your `PATH` to use it from
any plugin directory:

```bash
uv tool install .
qgsmith --help
```

Alternatively, install with `pipx`:

```bash
pipx install .
```

### Build and install a wheel

```bash
uv build
pip install dist/*.whl
qgsmith --help
```

`uv build` uses the `hatchling` build backend configured in `pyproject.toml` and writes artifacts to `dist/`.

### Arch Linux

With Git and `base-devel` installed, build `qgsmith-git` from upstream `master`:

```bash
cd packaging/archlinux
makepkg -si
```

The package includes Bash, Zsh and Fish completions. For other installation
methods, run `qgsmith --install-completion` and start a new shell.

## Starting a new plugin

Create a minimal QGIS plugin skeleton:

```bash
qgsmith project create maps --template minimal --layout src --no-input --no-setup
cd maps
qgsmith project check
qgsmith package build
```

The ZIP is in `dist/`. Use `qgsmith --help` to list command groups
and `qgsmith project create --help` to explore templates and layouts.

## Migrating an existing plugin

From the root of your existing plugin project, run:

```bash
qgsmith project migrate
```

qgsmith detects `metadata.txt` and settings from pb_tool or qgis-plugin-ci. It shows the proposed changes to `pyproject.toml` and asks for confirmation before writing. Removing old files is optional.

See [migration options and limitations](https://github.com/nextgis/qgsmith/blob/master/docs/index.md#migrating-an-existing-plugin).

## Which QGIS will run?

From the plugin directory, run **`qgsmith qgis info --no-input`**. Look for
`Selector` and `QGIS version`. If several usable installations are available
and the project has no saved choice, the command reports that a choice is
required. Omit `--no-input` to choose interactively for that invocation.

`qgsmith qgis list` shows available installations without starting QGIS.
In a qgsmith project, `Active` shows `Yes` for the saved installation.
If every row says `No`, no listed installation matches a saved choice.
Outside a qgsmith project this column is omitted.
Use the number in `#` to select an installation from the current list:

```bash
qgsmith qgis list
qgsmith qgis use 1
qgsmith qgis info --no-input
```

Numbers can change when installations change. `qgis use` prints the permanent
selector and saves the launch command, so renumbering preserves your choice.
For scripts, use a launcher path such as `/usr/bin/qgis` or a Flatpak selector such as
`system:com.nextgis.ngqgis.ltr/x86_64/stable`. The choice is stored in
`.qgsmith/configure.json`. Use `qgsmith qgis run --qgis SELECTOR` to override
it for one launch. If only one usable installation is available and no choice
is saved, qgsmith uses it automatically.

## Documentation

The [development guide](https://github.com/nextgis/qgsmith/blob/master/docs/index.md)
covers project configuration, builds, CI and releases. For translations, start with
[your first translation](https://github.com/nextgis/qgsmith/blob/master/docs/translations/start.md)
and finish by [checking the packaged translations](https://github.com/nextgis/qgsmith/blob/master/docs/translations/release.md).

## Try the plugin in an isolated profile

```bash
qgsmith profile create dev --isolated
qgsmith profile use dev --isolated
qgsmith plugin install --editable
qgsmith plugin enable
qgsmith qgis run
```

The profile lives in `.qgsmith/profiles/dev/`. `plugin enable` sets the
plugin to load on startup. `qgsmith project watch` rebuilds changed files;
automatic reload in a running QGIS session is currently unavailable.

## Development

With `pre-commit` and Go installed, enable the Git hook once per clone:

```bash
pre-commit install
pre-commit run --all-files
```

The hooks add SPDX headers to Python files, run Ruff, and check syntax,
whitespace, merge conflicts, filenames, large additions and private keys.
Review automatic fixes and stage them before retrying a commit.

Build the Sphinx guide from the repository root with Python 3.13:

```bash
uv run --no-project --python 3.13 --with-requirements docs/requirements.txt sphinx-build -W -b html docs build/docs/html
```

Open `build/docs/html/index.html`. Edit MyST Markdown in `docs/` and add new
pages to the navigation in `docs/index.md`. Keep unfinished material in
`docs/drafts/`, which Sphinx excludes from the build. The runtime API comes from the
Python docstrings. Building the guide does not require QGIS.

Install development dependencies and run the test suite:

```bash
uv sync --all-extras
uv run --all-extras pytest
```

Run Ruff:

```bash
uv run ruff check qgsmith tests
uv run ruff format qgsmith tests
```

Build the package:

```bash
uv build
```

## Project layout

```text
qgsmith/
├── cli/                  # Typer command-line adapter
├── features/             # Project, plugin, QGIS and other command groups
└── infrastructure/       # Shared filesystem operations
```

## License

qgsmith is licensed under the [GNU General Public License](https://github.com/nextgis/qgsmith/blob/master/LICENSE),
version 2 or (at your option) any later version (`GPL-2.0-or-later`).
