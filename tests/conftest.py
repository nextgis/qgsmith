# SPDX-License-Identifier: GPL-2.0-or-later

import sys
from importlib import import_module
from unittest.mock import Mock

import pytest
from i18n_host import host_modules


@pytest.fixture
def translation_runtime(monkeypatch):
    """Isolate the plugin import from the CLI interpreter and other tests."""
    package = import_module("qgsmith.features.i18n")
    qt = Mock(QCoreApplication=Mock, QTranslator=Mock, QObject=object)
    for name, module in host_modules(qt).items():
        monkeypatch.setitem(sys.modules, name, module)

    name = f"{package.__name__}.runtime"
    try:
        yield import_module(name)
    finally:
        for key in list(sys.modules):
            if key == name or key.startswith(name + "."):
                del sys.modules[key]
        vars(package).pop("runtime", None)
