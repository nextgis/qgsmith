# SPDX-License-Identifier: GPL-2.0-or-later

"""Qt-style translation calls and deferred translation markers."""

from qgis.PyQt.QtCore import QCoreApplication, QObject

RESERVED = {"obj", "context", "source", "disambiguation", "n", "id"}


def qtTr(
    obj: QObject,
    source: str,
    disambiguation: str | None = None,
    n: int = -1,
    **kwargs: object,
) -> str:
    """Translate through the receiving QObject, then format named fields.

    :param obj: QObject instance whose ``tr`` supplies the context.
    :param source: Source text to look up.
    :param disambiguation: Optional comment distinguishing identical texts.
    :param n: Plural count, or -1 for a non-plural lookup.
    :param kwargs: Values for ``str.format``; omit to keep braces literal.
    :raises TypeError: For a non-QObject or a reserved formatting name.
    """
    if not isinstance(obj, QObject):
        raise TypeError("qtTr requires a QObject instance")
    return _format(obj.tr(source, disambiguation, n), kwargs)


def qtTranslate(
    context: str,
    source: str,
    disambiguation: str | None = None,
    n: int = -1,
    **kwargs: object,
) -> str:
    """Translate in an explicit Qt context, then format named fields.

    :param context: Catalog context for the source text.
    :param source: Source text to look up.
    :param disambiguation: Optional comment distinguishing identical texts.
    :param n: Plural count, or -1 for a non-plural lookup.
    :param kwargs: Values for ``str.format``, applied only when supplied.
    :raises TypeError: If a formatting name is reserved for translation
        arguments (obj, context, source, disambiguation, n or id).
    """
    translated = QCoreApplication.translate(context, source, disambiguation, n)
    return _format(translated, kwargs)


def qtTrId(id: str, n: int = -1, **kwargs: object) -> str:
    """Look up an ID in the empty Qt context and format the result.

    :param id: Stable catalog identifier, also returned by Qt on a miss.
    :param n: Plural count, or -1 for a non-plural lookup.
    :param kwargs: Optional named fields subject to ``qtTranslate`` rules.
    """
    return _format(qtTranslate("", id, None, n), kwargs)


def QT_TRID_NOOP(id: str) -> str:
    """Mark an ID for extraction and return it unchanged for later lookup.

    ``QT_TRID_N_NOOP`` marks a plural ID with the same return value.
    """
    return id


QT_TRID_N_NOOP = QT_TRID_NOOP


def QT_TRANSLATE_NOOP3(
    context: str, source: str, disambiguation: str
) -> tuple[str, str]:
    """Mark text for deferred translation in the given extraction context.

    :return: Source and disambiguation only. Supply the context again at
        lookup time. ``QT_TRANSLATE_N_NOOP3`` marks the plural equivalent.
    """
    return source, disambiguation


QT_TRANSLATE_N_NOOP3 = QT_TRANSLATE_NOOP3


def _format(translated: str, values: dict[str, object]) -> str:
    if reserved := RESERVED.intersection(values):
        raise TypeError(f"Reserved translation arguments: {sorted(reserved)}")
    return translated.format(**values) if values else translated
