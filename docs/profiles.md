# Selecting and running QGIS

`qgsmith qgis list` numbers native and Flatpak installations of QGIS and
NextGIS QGIS. Use `qgsmith qgis info 2` to inspect the second entry or
`qgsmith qgis use 2` to save it. The `Active` column marks the project choice.
Numbers refer to the current list. For automation, use the stable selector
printed by `qgis use` or returned by `qgis list --json`.
Flatpak selectors include the installation scope, application ID, architecture
and branch. For example, to inspect a system-wide NextGIS LTR installation:

```bash
qgsmith qgis info system:com.nextgis.ngqgis.ltr/x86_64/stable
```

Use `qgsmith qgis info` to inspect a runtime and `qgsmith qgis use /usr/bin/qgis`
to save the selection for the project. Replace the path with your installation.
`qgis python` runs the selected interpreter with PyQGIS on its import path.
Pass interpreter arguments after `--`. Scripts that need a `QgsApplication`
must create and initialize it themselves. `qgis shell` opens a child shell.

```bash
qgsmith qgis python -- -c "from qgis.core import Qgis; print(Qgis.QGIS_VERSION)"
qgsmith qgis run example.qgz --no-splash --no-plugins
qgsmith qgis ps --json
```

`qgis run` returns after starting the process. Use `--wait` to wait for exit.
On Linux, `qgis ps` lists detected instances. `qgis stop --pid PID` asks the
main window to close. Respond to any unsaved changes prompt in QGIS.
`qgis restart --pid PID` checks whether it can reproduce the launch before
requesting closure and waits for the original process to exit. Both commands
require a verifiable local X11 or XWayland window, XRes and Linux pidfds.

To inspect a trusted Qt Designer file with QGIS widgets, run
`qgsmith forms preview forms/settings.ui`. Close the preview window to return
to the terminal. The preview uses a temporary profile. Custom widgets can
execute Python code.

## Configuring a plugin project

`profile list` shows user profiles and project-local profiles. To keep test
settings separate from your usual QGIS configuration, run these commands
from the plugin project after choosing an installation:

```bash
qgsmith profile create dev --isolated
qgsmith profile use dev --isolated
qgsmith profile info
qgsmith plugin install --editable
qgsmith plugin info
qgsmith plugin enable
qgsmith qgis run
```

Isolated profiles live in `.qgsmith/profiles/`. New profiles default to the
user scope. Use `--user` or `--isolated` to distinguish identical names.
`profile use` saves a separate choice for each installation, including
NextGIS LTR and Edge. A one-off `qgis run --profile dev --isolated`
does not change it. Before removing a profile, close QGIS and select a
different profile. Review `profile remove dev --isolated --dry-run` first:
removal deletes the profile's settings and installed plugins. It requires
process discovery on Linux and stops if the profile might still be in use.

`plugin enable` and `plugin disable` change autoload for the next QGIS
session. `plugin info` reports installation, autoload and session state
separately. Live `load`, `unload` and `reload` require a DevTools interface
that is not yet available. With `--now`, qgsmith skips the session action
if no instance is running. If it cannot verify that or contact the instance,
it stops before changing files.

`project watch --no-reload` builds once and groups subsequent edits into
rebuilds until Ctrl+C. Fix a reported error and save the file to retry.
`--run` requests a QGIS launch after a successful build if no matching
instance is running. Automatic plugin reload is currently unavailable.

`project setup` records an existing QGIS installation and profile and can
configure VS Code. It does not create a virtual environment. `--qgis` accepts
an executable path, a version, or a distribution when the match is unique.
`plugin install` and `plugin uninstall` accept `-o PATH` for an explicit
installation directory. Uninstallation and `plugin install --force` require
an installation recorded by qgsmith and refuse to remove a directory with
untracked or modified files. Editing sources linked by an editable install
does not block a reinstall.
