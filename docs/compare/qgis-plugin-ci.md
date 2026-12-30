# qgsmith vs qgis-plugin-ci

Keep [qgis-plugin-ci 2.11.1](https://pypi.org/project/qgis-plugin-ci/2.11.1/)
if your release depends on its Transifex commands or your existing pipeline
already handles packaging and publication. Consider qgsmith when you want
to run the same project checks locally and in CI, then load the release ZIP
in QGIS Desktop before publishing it.

## What changes in a release?

| Task | qgis-plugin-ci | qgsmith |
| --- | --- | --- |
| Configure packaging | `.qgis-plugin-ci`, `setup.cfg` or `pyproject.toml` | `[project]` and `[tool.qgsmith]` in `pyproject.toml` |
| Choose a version | Pass a version to `package` or `release` | Set `project.version`; generated release workflows check the `v{version}` tag |
| Manage translations | Push and pull translations through Transifex | [Update, exchange and check Qt catalogs](../translations/exchange.md); keep Transifex synchronization separate |
| Automate releases | Call `qgis-plugin-ci release` from your pipeline | Generate a [workflow](../ci.md) for Forgejo, GitHub or GitLab and opt into publication with `--release` |
| Publish to the QGIS plugin repository | Supported by the release command | Configure a [publication target](../releases.md) separately; generated forge releases do not automatically submit to QGIS |

For example, set `version = "1.2.3"` under `[project]` and tag the release `v1.2.3`.
Pushing the tag does not increment the version.

## Try a build before switching publication

```bash
qgsmith project migrate --from qgis-plugin-ci --dry-run
qgsmith project migrate --from qgis-plugin-ci
qgsmith project check
qgsmith package build
qgsmith tools setup --ci github --diff
```

Decline cleanup and leave your current release job in place. If several
configurations exist, select one explicitly, for example `--from setup.cfg`.
Review the imported plugin source, project slug and translation languages.
Recreate publishing targets, credentials, security exemptions and custom Qt
commands separately. Compare the ZIP metadata and catalogs, then test a
branch build before enabling a tag trigger. Disable the old release job
before both pipelines can publish the same version.

[Migration options](../migration.md) · [QGIS Plugin CI documentation](https://qgis.github.io/qgis-plugin-ci/)
