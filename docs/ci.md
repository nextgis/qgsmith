# Continuous integration

Each workflow builds one ZIP and passes its SHA-256 to the Desktop jobs.
The jobs use [pytest-qgsmith](https://github.com/nextgis/pytest-qgsmith/blob/main/GUIDE.md)
to test the installed plugin. Start with a branch build before enabling releases.

## GitHub Actions and GitLab CI

For GitHub Actions or GitLab CI, use `qgsmith tools setup --ci github` or
`qgsmith tools setup --ci gitlab`. This creates `.github/workflows/plugin.yml`
or `.gitlab-ci.yml` and two scripts under `.github/` or `.gitlab/`.
Check `--diff` before replacing existing CI. Set `PACKAGES_INDEX` to the
HTTPS simple index URL hosting the pinned wheels, `PACKAGES_USERNAME` to
its user, and `PACKAGES_TOKEN` to a read-only secret. Use Actions variables
for the first two on GitHub and CI/CD variables on GitLab. Restrict secrets
to trusted branches and tags. Fork pull requests do not run these jobs.

For `--release`, configure `[tool.qgsmith.publish.github]` with
`provider = "github"`, `repository = "owner/maps"`, `tag = "v{version}"`.
For GitLab use `[tool.qgsmith.publish.gitlab]`, `provider = "gitlab"`,
`repository = "gitlab.com/group/maps"` and the same tag pattern.
GitHub grants `contents: write` only to the release job. GitLab requires
a protected `GITLAB_TOKEN` scoped to the `release` environment for `glab`.
The jobs assume Linux x86-64 containers with apt packages for `gh` or `glab`.

## Forgejo Actions

Generate a Forgejo Actions workflow with `qgsmith tools setup --ci forgejo`.
Add `--release` to publish on `v{version}` tag pushes using the `forgejo`
target in [Forgejo releases](releases.md). Preview with `--diff` or `--dry-run`. Updating a different
existing file requires confirmation (`--yes` for unattended replacement).
Repeat `--release` when regenerating to keep publication enabled.
`tools list` reports an existing workflow. `tools check --ci forgejo`
checks that all three files exist without contacting the runner.

The generated `.forgejo/workflows/plugin.yml`, `.forgejo/setup.sh` and
`.forgejo/install.sh` belong to the plugin project. Review them before
pushing. The workflow runs on pushes to `main` or `master` and on manual
dispatch. Use trusted branches and protect release tags. It assumes an
x86-64 Linux runner labelled `docker`, a `dist/` output directory and
Forgejo Packages under the repository owner. Set `PACKAGES_TOKEN` to a
read-only package token. The install script pins development wheels by
version and SHA-256; update both for your own registry. Release jobs use
the automatic repository token with `fj` and require release write access.

## Test matrix and artifacts

The generator selects the 3.44 and 4.4 image lines within `requires-qgis`.
It detects Ruff configuration and tests under `tests/` and `integration/`
at generation time. Add plugin-specific dependencies to the setup script.
The build uploads one checked ZIP; each Desktop job verifies its digest
and runs the built-in lifecycle test twice in the same process. Publication
waits for all Desktop jobs and verifies the digest again without rebuilding.
