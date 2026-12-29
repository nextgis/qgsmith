# SPDX-License-Identifier: GPL-2.0-or-later

"""Run inside QGIS Python without importing the qgsmith CLI."""

import io
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import ModuleType
from xml.etree import ElementTree


def _show(form: Path, profile: str) -> int:
    os.environ["QGIS_CUSTOM_CONFIG_PATH"] = profile
    try:
        from qgis import gui
        from qgis.core import QgsApplication
        from qgis.PyQt import sip, uic
    except ImportError as error:
        _error(f"PyQGIS GUI is unavailable: {error}")
        return 1

    prefix = os.environ.get("QGIS_PREFIX_PATH")
    if prefix:
        QgsApplication.setPrefixPath(prefix, True)
    app = QgsApplication([], True, profile, "external")
    app.initQgis()
    try:
        # Loading a form calls code from Qt and from its custom widgets.
        try:
            window = uic.loadUi(_designer_form(form, gui))
        except Exception as error:
            _error(
                f"{type(error).__name__}: {error}. "
                "Check the form and its custom widgets."
            )
            return 1
        try:
            window.show()
            return app.exec()
        finally:
            if not sip.isdeleted(window):
                sip.delete(window)
    finally:
        app.exitQgis()


def _designer_form(form: Path, gui: ModuleType) -> io.BytesIO:
    tree = ElementTree.parse(form)
    if tree.getroot().tag != "ui" or tree.find("widget") is None:
        raise ValueError("Expected a Qt Designer document with a root widget")
    # Designer can write native headers; PyQt needs their Python module.
    for widget in tree.findall("./customwidgets/customwidget"):
        name = widget.findtext("class", "")
        header = widget.find("header")
        if header is None or not name.startswith("Qgs"):
            continue
        native_header = Path(header.text or "").name.lower()
        if native_header == f"{name.lower()}.h" and hasattr(gui, name):
            header.text = "qgis.gui"
    # The worker runs in the form's directory, so relative artwork paths
    # still resolve when uic receives an in-memory document.
    return io.BytesIO(ElementTree.tostring(tree.getroot(), encoding="utf-8"))


def _error(text: str) -> None:
    print(f"qgsmith-preview: {' '.join(text.splitlines())}", file=sys.stderr)


if __name__ == "__main__":
    form = Path(sys.argv[1])
    if len(sys.argv) > 2:
        sys.exit(_show(form, sys.argv[2]))
    # Flatpak needs a temporary profile in its own filesystem namespace.
    with TemporaryDirectory(prefix="qgsmith-preview-") as sandbox_profile:
        sys.exit(_show(form, sandbox_profile))
