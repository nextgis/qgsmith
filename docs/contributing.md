# Development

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
pages to the navigation in `docs/index.md`. Keep drafts outside the repository.
The runtime API comes from the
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
