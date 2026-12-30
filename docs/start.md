# Install qgsmith and build your first plugin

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

## Arch Linux

With `base-devel` and Git installed, run the following from the repository
root to build the development package from the upstream `master` branch:

```bash
cd packaging/archlinux
makepkg -si
```

The `qgsmith-git` package installs completions for Bash, Zsh and Fish in
their system directories. Start a new shell to pick them up. Bash requires
`bash-completion` for automatic loading. For other installation methods,
use `qgsmith --show-completion` to inspect the script for your shell or
`qgsmith --install-completion` to install it for your user.

## Command-line quick start

Run `qgsmith -h` for command groups, `qgsmith package -h` for a group's
actions, and `qgsmith package build -h` for arguments and examples. A group
with no action displays the same help. `qgsmith -V` prints the installed version.

```bash
qgsmith project create maps --template minimal --layout src --no-input --no-setup
qgsmith --project maps project info
qgsmith --project maps project check
qgsmith --project maps project build
qgsmith --project maps package build -o artifacts
qgsmith package info artifacts/maps-0.1.0.zip --tree
qgsmith --project maps package check artifacts/maps-0.1.0.zip
qgsmith qgis list --json
```

`--project PATH` selects that exact project directory; without it, qgsmith
searches the working directory and its parents. Explicit paths such as
`-o artifacts` are relative to the invocation directory. Configured paths
and defaults are relative to the project. `package info` and `qgis list`
work without a project. `qgis list` searches afresh without launching or
probing QGIS and does not cache its results.

Run `qgsmith project create` in a terminal to choose a template, layout and
plugin metadata. Choose `minimal` for a skeleton, `processing` for a provider
with an example algorithm, or `dock` or `dialog` for a panel or dialog opened
from the Plugins menu. Add `--with-tests` to generate a pytest smoke test.
Prefer Python identifiers such as `my_plugin`. QGIS supports `my-plugin`,
but importing it requires dynamic or relative imports. `project create`
warns once and keeps the requested plugin name.

For `qgsmith project create maps`, choose the layout relative to `pyproject.toml`:

| Layout | Plugin entry point |
| --- | --- |
| `--layout root` (CLI default) | `__init__.py` |
| `--layout flat` | `maps/__init__.py` |
| `--layout src` | `src/maps/__init__.py` |

Creation preserves unrelated files in an existing directory. If any planned
file already exists, qgsmith lists the conflicts and stops. For an existing
plugin, use `project setup` to configure it. On Windows, create projects on
a local drive without junctions in the destination path.

`project info` shows metadata, paths, components and the saved QGIS selection
without launching QGIS. `project check` checks the configuration, package
structure, metadata, Python syntax, forms, resources and translations without
writing build outputs. Use `--strict` to treat warnings as errors.
