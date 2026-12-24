# qgsmith

`qgsmith` is a command-line helper for developing QGIS plugins in an existing Python project. It discovers and validates QGIS runtimes, caches the results, and safely updates project configuration for Ruff, pre-commit, `.gitignore`, and VS Code.

> **Note:** `qgsmith` configures an existing project. It does not scaffold or initialize a new QGIS plugin from scratch. The project must already contain a `pyproject.toml` with a `[project].name` entry.

## Features

- Discover QGIS installations on Linux, macOS, and Windows.
- Validate QGIS runtimes by running a small metadata probe inside QGIS.
- Cache validated environments in `.qgsmith/qgis.json`.
- Configure Ruff in `pyproject.toml`.
- Merge qgsmith-managed pre-commit hooks into `.pre-commit-config.yaml`.
- Update `.gitignore` with Python, Qt, and qgsmith entries.
- Configure VS Code settings and an attach-to-QGIS debug configuration.
- Preserve existing user configuration where possible, including JSONC comments in VS Code files.

## Requirements

- Python `>= 3.10`
- A QGIS installation for `qgsmith qgis detect`
- Optional: `pre-commit` on `PATH` if you want qgsmith to install Git hooks
- Optional: VS Code if you use `qgsmith config vscode`

## Install

### From source with `uv`

```bash
git clone <repository-url>
cd qgsmith
uv sync
uv run qgsmith --help
```

### Install as a CLI tool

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

## Starting a new plugin

Create a minimal QGIS plugin skeleton:

```bash
    qgsmith init my-plugin
    cd my-plugin
```

`qgsmith pack` and `qgsmith install` generate `metadata.txt` from the project
version, authors, keywords and URLs plus this plugin configuration:

```toml
[tool.qgsmith]
display-name = "Map Browser"
description = "Find basemaps."
about = "Browse maps and choose a basemap for your project."
requires-qgis = ">=3.32,<5"
category = "Web"
has-processing-provider = true
has-server-interface = false
supports-qt6 = true
icon = "assets/icon.svg"
requires-plugins = ["Example Plugin==1.2"]

[tool.qgsmith.locales.ru]
description = "Поиск подложек."

[tool.qgsmith.urls.ru]
Homepage = "https://example.org/ru/"

[tool.qgsmith.translations.metadata-files]
de = "translations/de.ts"
fr = "translations/fr.xlf"
```

The first four keys are required. The documented categories are `Raster`, `Vector`,
`Database`, `Mesh` and `Web`. Other names are preserved with a warning.
To suppress it, set `ignore = ["unknown-category"]` under
`[tool.qgsmith.checks]`. The icon is relative to the Python package and is
included automatically. `about` and `changelog` accept text or `{ file = "..." }`
relative to the project. `requires-qgis` takes a minimum `>=X.Y[.Z]` and an
optional `<` or `<=` upper bound. Without a maximum, the range ends at X.99.
Each segment is 0–99. Plugin dependencies use display names, optionally with
`==version`. Project and dependency versions follow PEP 440.

Metadata translations use TS or Qt-compatible XLIFF (`.xlf`, `.xliff`, via
`lconvert` on PATH). Preserve the context `<project.name>.metadata`, the
original source string and the disambiguation comment containing the field
key, e.g. `description`. File paths are project-relative. Inline values take
precedence. Configure localized links (Homepage, Repository, Issues) in the
`[tool.qgsmith.urls.<locale>]` table. They are excluded from translation catalogs.
`Documentation` and `Video` in `[project.urls]` and localized URL tables
become `user_guide` and `video`. Plugins can read them with
`qgis.utils.pluginMetadata` using the localized key.

Set `ts-files = ["src/my_plugin/i18n/*.ts"]` under `[tool.qgsmith.translations]`
to compile Qt catalogs with `lrelease` on PATH. `pack` and `install` place
each `.qm` at the matching path inside the plugin without modifying the
source directory. No `package-data` entry is needed for compiled catalogs.

`install --editable` creates file symlinks after testing support in the
selected destination. On Windows this may require Developer Mode or symlink
privileges. Changes to linked files are visible on reload. Reinstall with
`--editable --force` to refresh generated files or add and remove links.

Pass `--with-tests` to also scaffold `tests/` with a pytest smoke test.

Next steps:

```bash
    qgsmith install --editable   # make the plugin visible in QGIS
    qgsmith pack                 # build a distributable zip
```

## Usage

Run `qgsmith` from inside your QGIS plugin project, or from any subdirectory of it. The tool searches upward for the nearest `pyproject.toml` with a `[project].name` entry.

```bash
qgsmith --help
```

### Commands

#### `qgsmith init`

Create a minimal QGIS plugin project from scratch.

```bash
    qgsmith init
    qgsmith init my-plugin --qgis-min 3.40 --qgis-max 4.99
    qgsmith init --with-tests
```

The command writes `pyproject.toml`, `README.md`, `LICENSE`, `.gitignore`,
and `src/<package>/` with `__init__.py` (exposing `classFactory`) and
`plugin.py`. Pass `--with-tests` to add a `tests/` directory.

`metadata.txt` is not written by `init`; it is generated by
`qgsmith install` and `qgsmith pack`.

Pass `--force` to overwrite generated files if `pyproject.toml` already
exists. **Destructive**: any edits to generated files are lost.

#### `qgsmith qgis detect`

Discover QGIS installations, validate them, and write the local cache.

```bash
qgsmith qgis detect
```

The cache is written to:

```text
.qgsmith/qgis.json
```

If no usable QGIS runtime is found, an empty cache is written.

#### `qgsmith config pre-commit`

Update `.gitignore`, `.pre-commit-config.yaml`, and the qgsmith-managed Ruff configuration in `pyproject.toml`.

```bash
qgsmith config pre-commit
```

To install pre-commit hooks after updating the configuration:

```bash
qgsmith config pre-commit --install
```

To explicitly skip hook installation:

```bash
qgsmith config pre-commit --no-install
```

If `--install` is not specified and `pre-commit` is available on `PATH`, qgsmith may prompt interactively before installing hooks.

#### `qgsmith config vscode`

Configure VS Code for a cached QGIS runtime.

```bash
qgsmith config vscode
```

If multiple QGIS environments are cached, select one explicitly:

```bash
qgsmith config vscode --environment 1
```

You can also pass the path to a cached QGIS executable:

```bash
qgsmith config vscode --environment /path/to/qgis
```

This command updates:

- `.gitignore`
- `.vscode/settings.json`
- `.vscode/launch.json`

It sets the Python interpreter to the QGIS-associated Python executable, adds QGIS analysis paths, and creates a debug configuration named `qgsmith: Attach QGIS`.

> Run `qgsmith qgis detect` before `qgsmith config vscode`.

## Check and publish a plugin

Install `qgsmith[check]` for Bandit, or `qgsmith[check,repka]` to also use
Repka. The `check` extra also includes detect-secrets and Flake8. Run the
commands from a trusted project containing `pyproject.toml`.
Configure named destinations there:

```toml
[tool.qgsmith.publish.official]
provider = "qgis"

[tool.qgsmith.publish.github]
provider = "github"
repository = "owner/project"
tag = "{version}"
title = "v{version}"

[tool.qgsmith.publish.internal]
provider = "gitlab"
repository = "gitlab.example.com/group/project"
tag = "v{version}"

[tool.qgsmith.publish.repka]
provider = "repka"
repository = "qgis"
server = "https://rm.nextgis.com"
```

```bash
qgsmith check
qgsmith check dist/example-1.0.zip
qgsmith check --qgis --offline dist/example-1.0.zip
qgsmith check --qgis dist/example-1.0.zip
qgsmith publish --all --dry-run dist/example-1.0.zip
qgsmith publish -t github -t official dist/example-1.0.zip
```

Without a ZIP, `check` builds in `dist/` and `publish` builds in a temporary
directory. Both validate archive paths, the 512 MiB unpacked size limit,
the plugin entry point, required metadata, project version and Python syntax
under the running interpreter. Bandit and detect-secrets scan the extracted
package. Findings or failures in these two scans stop publication. Secret
verification over the network is disabled; reports omit matched values.
Flake8 reports advisory counts. These checks do not guarantee moderation
approval or compatibility with other Python versions.

`--dry-run` prints the SHA-256 and destinations offline. A real run asks for
confirmation (`--yes` skips only this general prompt), checks all destinations, then sends the same
ZIP in order. For an existing release, qgsmith compares the same-name ZIP
(the version download for QGIS) by SHA-256 and skips identical content.
Missing, ambiguous or unreadable assets stop the batch before uploads.
Different content requires explicit `--replace`, for example:

```bash
qgsmith publish -t github --replace dist/example-1.0.zip
```

Replacement never moves Git tags. QGIS conflicts always stop the batch.
GitHub temporarily exposes a `pending-*.zip` asset, verifies it, renames the
old asset to `previous-*.zip`, promotes the new file and removes the backup.
Inspect both names after interruption. GitLab requires project uploads and
the uploads download API (GitLab 17.4+); it updates the release link and
leaves the old upload in place. External links are unsupported. Repka updates
the release asset list through the SDK. GitHub, GitLab and Repka verify the
resulting ZIP digest. A failed operation stops the
batch; earlier uploads remain. Inspect remote state before retrying and select
only missing destinations. Remote checks and writes are not atomic.

- **GitHub**: authenticate `gh`. If omitted, `repository` is inferred from a
  github.com `project.urls.Repository` URL.
- **GitLab**: authenticate `glab`. Use `group/project` on gitlab.com or include
  the host for self-managed instances. Both Git providers require a published
  tag. The default tag is `{version}`, the title is `v{version}`, and release
  notes use the packaged changelog.
- **Repka**: configure `repka-sdk` credentials for the selected HTTPS server
  (default `https://rm.nextgis.com`). The QGIS repository and package must
  already exist. Set `package` if its name differs from `project.name`.
- **QGIS**: set `QGIS_PLUGIN_TOKEN` to an access token for the existing plugin
  at plugins.qgis.org. The command checks that the new version page appears.
  Approval is a separate step. Keep credentials outside `pyproject.toml`.

### Official QGIS pre-upload checklist

`qgsmith check --qgis` runs the automated review without an upload token and
prints the six manual confirmations. `--offline` and `publish --dry-run` skip
network and source comparisons. Every real batch containing a `qgis` provider
requires the full review and six explicit answers before any upload. Neither
`--yes` nor an earlier successful check supplies these answers.

1. Confirm ZIP layout. The QGIS policy additionally checks a 25 MB maximum,
   numeric version, changelog, license file, email, optional icon, hidden
   directories, native binaries and bytecode. Scripts and executable bits
   produce warnings. Inspect license compatibility (GPLv2 or later), external
   dependencies in About, and platform-specific requirements yourself.
2. Confirm source equivalence. Use a clean Git checkout with a tracked README,
   build configuration and plugin sources. Do not commit ZIPs. Local HEAD must
   equal the anonymous HTTPS repository HEAD or tag `VERSION` or `vVERSION`.
   qgsmith rebuilds the manifest and compares metadata and mapped source files.
   Qt tools are required for projects with generated files. Compiled `.qm`
   contents and RCC index bytes are excluded; generated Python code is checked.
3. Read the English description. The automated test only rejects obvious
   omissions; confirm it describes the plugin's purpose.
4. Confirm the homepage explains usage, the tracker accepts issues, and the
   repository exposes public source. qgsmith checks public HTTPS responses
   for these three fields. Check any additional links manually.
5. Test this exact version in QGIS, including installation and startup.
6. Consent to plugin management email, keep the metadata address current and
   respond to correspondence. Do not put tokens in metadata or project files.

These are conservative local checks. The server applies its own rules
asynchronously. Check the version's Security tab and email after submission.
Preserve the package identifier between releases. See the official
[publishing guidelines](https://plugins.qgis.org/docs/publish),
[approval process](https://plugins.qgis.org/docs/approval),
[FAQ](https://plugins.qgis.org/docs/faq) and
[security scanning](https://plugins.qgis.org/docs/security-scanning).

## Typical workflow

```bash
# 1. Enter an existing QGIS plugin project
cd /path/to/my-qgis-plugin

# 2. Discover and cache QGIS runtimes
qgsmith qgis detect

# 3. Configure pre-commit, Ruff, and .gitignore
qgsmith config pre-commit --install

# 4. Configure VS Code for a cached QGIS runtime
qgsmith config vscode
```

## Generated and managed files

`qgsmith` may update the following files:

| File | Purpose |
| --- | --- |
| `.qgsmith/qgis.json` | Cache of validated QGIS environments |
| `pyproject.toml` | qgsmith-managed Ruff configuration |
| `.pre-commit-config.yaml` | Merged pre-commit hook configuration |
| `.gitignore` | Managed block with Python, Qt, and qgsmith entries |
| `.vscode/settings.json` | Python interpreter and analysis paths |
| `.vscode/launch.json` | `qgsmith: Attach QGIS` debug configuration |

Configuration updates are designed to preserve unrelated user settings. Managed blocks and keys are updated in place rather than replacing entire files.

## Development

Install development dependencies and run the test suite:

```bash
uv sync --all-extras
uv run --all-extras pytest
```

Run Ruff:

```bash
uv run ruff check .
uv run ruff format .
```

Build the package:

```bash
uv build
```

## Project layout

```text
qgsmith/
├── cli/                  # Typer command-line adapter
├── features/
│   ├── config/           # Ruff, pre-commit, gitignore, VS Code configuration
│   └── qgis/             # QGIS discovery, probing, cache, and models
├── infrastructure/       # Atomic file writes and JSONC support
└── project/              # Project root and source discovery
```

## License

qgsmith is licensed under the [GNU General Public License](LICENSE),
version 2 or (at your option) any later version (`GPL-2.0-or-later`).
