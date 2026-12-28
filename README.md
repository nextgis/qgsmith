# qgsmith

Create, translate, build and publish QGIS plugins from the command line.

## Features

- Maintain Qt translations, compile Designer forms and verify plugin archives.
- Discover QGIS installations on Linux, macOS, and Windows.
- Validate QGIS runtimes by running a small metadata probe inside QGIS.
- Configure Ruff in `pyproject.toml`.
- Merge qgsmith-managed pre-commit hooks into `.pre-commit-config.yaml`.
- Update `.gitignore` with Python, Qt, and qgsmith entries.
- Configure VS Code settings and an attach-to-QGIS debug configuration.
- Preserve existing user configuration where possible, including JSONC comments in VS Code files.

## Requirements

- Python `>= 3.10`
- A QGIS installation for `qgsmith project setup`
- Optional: `pre-commit` on `PATH` if you want qgsmith to install Git hooks
- Optional: VS Code for `qgsmith tools setup vscode`

## Install

### From source with `uv`

```bash
git clone https://github.com/nextgis/qgsmith.git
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
qgsmith project create maps --layout src --no-setup
cd maps
qgsmith project build
qgsmith package build
```

`qgsmith package build` and `qgsmith plugin install` generate `metadata.txt` from the project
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
icon = "src/maps/assets/icon.svg"
requires-plugins = ["Example Plugin==1.2"]

[tool.qgsmith.locales.de]
description = "Basiskarten suchen."

[tool.qgsmith.urls.de]
Homepage = "https://example.org/de/"

[tool.qgsmith.i18n]
languages = ["de", "fr"]
```

The first four keys are required. The documented categories are `Raster`, `Vector`,
`Database`, `Mesh` and `Web`. Other names are preserved with a warning.
To suppress it, set `ignore = ["unknown-category"]` under
`[tool.qgsmith.checks]`. The icon path starts at `pyproject.toml` and must
point inside the plugin package. The build includes it automatically and
sets `experimental` for PEP 440 prereleases. `about` and `changelog` accept text or `{ file = "..." }`
relative to the project. `requires-qgis` takes a minimum `>=X.Y[.Z]` and an
optional `<` or `<=` upper bound. Without a maximum, the range ends at X.99.
Each segment is 0–99. Plugin dependencies use display names, optionally with
`==version`. Project and dependency versions follow PEP 440.

## Documentation

The [translation guide](docs/index.md) covers the i18n workflow from
[your first translation](docs/translations/start.md) to
[checking the packaged translations](docs/translations/release.md).

`plugin install --editable` creates file symlinks after testing support in the
selected destination. On Windows this may require Developer Mode or symlink
privileges. Changes to linked files are visible on reload. Reinstall with
`--editable --force` to refresh generated files or add and remove links.

Pass `--with-tests` to also scaffold `tests/` with a pytest smoke test.

Next steps:

```bash
qgsmith project setup
qgsmith plugin install --editable
```

## Usage

Run `qgsmith` from inside your QGIS plugin project, or from any subdirectory of it. The tool searches upward for the nearest `pyproject.toml` with a `[project].name` entry.

```bash
qgsmith --help
```

Use `qgsmith --project ./maps package build -o artifacts` to build another
project. Explicit paths such as `artifacts` are relative to the current
directory. Paths in `pyproject.toml` are relative to the project root.

`qgsmith qgis list` searches for installations without launching QGIS.
Use `project setup --qgis PATH --profile NAME` to select an installation
and an existing profile. Add `--no-vscode` to skip editor configuration.
`plugin uninstall` checks the recorded installation before removal. If the
record is missing or the files have changed, inspect the directory manually.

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
qgsmith package check
qgsmith package check dist/example-1.0.zip
qgsmith package check --target official --offline dist/example-1.0.zip
qgsmith package check --target official dist/example-1.0.zip
qgsmith package publish --all --dry-run dist/example-1.0.zip
qgsmith package publish -t github -t official dist/example-1.0.zip
```

Without a ZIP, both commands build the current project. They validate
archive paths, the 512 MiB unpacked size limit,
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
qgsmith package publish -t github --replace dist/example-1.0.zip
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

`qgsmith package check --target official` runs the automated review without an upload token and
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

# 2. Find QGIS and choose a profile
qgsmith qgis list
qgsmith project setup --no-vscode

# 3. Configure pre-commit, Ruff, and .gitignore
qgsmith tools setup pre-commit ruff gitignore --install

# 4. Configure VS Code
qgsmith tools setup vscode
```

## Generated and managed files

`qgsmith` may update the following files:

| File | Purpose |
| --- | --- |
| `.qgsmith/configure.json` | Selected QGIS installation and profile settings |
| `pyproject.toml` | qgsmith-managed Ruff configuration |
| `.pre-commit-config.yaml` | Merged pre-commit hook configuration |
| `.gitignore` | Managed block with Python, Qt, and qgsmith entries |
| `.vscode/settings.json` | Python interpreter and analysis paths |
| `.vscode/launch.json` | `qgsmith: Attach QGIS` debug configuration |

Configuration updates are designed to preserve unrelated user settings. Managed blocks and keys are updated in place rather than replacing entire files.

## Development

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
uv run ruff check .
uv run ruff format .
```

Build the package:

```bash
uv build
```

## License

qgsmith is licensed under the [GNU General Public License](LICENSE),
version 2 or (at your option) any later version (`GPL-2.0-or-later`).
