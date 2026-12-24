"""Read plugin-scoped metadata catalogs independently of string extraction."""

import subprocess
from pathlib import Path
from xml.etree import ElementTree

from qgsmith.project.context import ProjectContext

from .versions import MetadataError


def _qt_fields(path: Path, context: str, original: dict[str, str]) -> dict:
    try:
        if path.suffix.lower() == ".ts":
            tree = ElementTree.parse(path).getroot()
        elif path.suffix.lower() in {".xlf", ".xliff"}:
            tree = ElementTree.fromstring(_convert_xliff(path))
        else:
            raise MetadataError(f"Unsupported metadata catalog: {path}")
    except ElementTree.ParseError as exc:
        raise MetadataError(f"Invalid TS catalog {path}: {exc}") from exc
    result = {}
    for node in tree.findall("context"):
        if node.findtext("name") == context:
            _read_messages(node, original, result)
    return result


def _read_messages(node, original: dict[str, str], result: dict) -> None:
    for message in node.findall("message"):
        key = message.findtext("comment")
        translation = message.find("translation")
        if translation is None or translation.get("type"):
            continue
        text = translation.text
        if not text:
            continue
        if key in original and original[key] == message.findtext("source"):
            result[key] = text.split(",") if key == "keywords" else text


def _convert_xliff(path: Path) -> bytes:
    try:
        return subprocess.run(
            [
                "lconvert",
                "-if",
                "xlf",
                "-i",
                str(path),
                "-of",
                "ts",
                "-o",
                "-",
            ],
            check=True,
            capture_output=True,
        ).stdout
    except FileNotFoundError as exc:
        raise MetadataError(
            "XLIFF metadata requires lconvert on PATH"
        ) from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode(errors="replace").strip()
        raise MetadataError(f"Cannot convert {path}: {detail}") from exc


def translations(project: ProjectContext, original: dict[str, str]) -> dict:
    settings = project.qgsmith_settings.get("translations", {})
    if not isinstance(settings, dict):
        raise MetadataError("translations must be a table")
    files = settings.get("metadata-files", {})
    if not isinstance(files, dict):
        raise MetadataError("translations.metadata-files must be a table")
    context = f"{project.name}.metadata"
    result = {}
    for locale, filename in files.items():
        if not isinstance(filename, str):
            raise MetadataError("Expected a metadata catalog path")
        path = (project.root / filename).resolve()
        if (
            not path.is_relative_to(project.root.resolve())
            or not path.is_file()
        ):
            raise MetadataError(f"Invalid metadata catalog: {filename}")
        result[locale] = _qt_fields(path, context, original)
    return result
