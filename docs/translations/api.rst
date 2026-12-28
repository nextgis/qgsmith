Translation runtime API
=======================

Import these names from the installed plugin package, for example
``from maps.i18n import Translations, qtTranslate``. See :doc:`runtime`
for plugin integration.

.. currentmodule:: qgsmith.features.i18n.runtime

Language and loader
-------------------

.. autofunction:: interface_language

.. autoclass:: Translations
   :members: load, unload
   :class-doc-from: both

Translation functions
---------------------

.. autofunction:: qtTr

.. autofunction:: qtTranslate

.. autofunction:: qtTrId

Deferred translation
--------------------

``QT_TR_NOOP``, ``QT_TR_N_NOOP``, ``QT_TRANSLATE_NOOP`` and
``QT_TRANSLATE_N_NOOP`` return the source string. The ``NOOP3`` variants
return a pair containing the source and disambiguation.

.. autofunction:: QT_TRANSLATE_NOOP3

.. autofunction:: QT_TRANSLATE_N_NOOP3

.. autofunction:: QT_TRID_NOOP

.. autofunction:: QT_TRID_N_NOOP
