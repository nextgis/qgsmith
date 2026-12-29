# SPDX-License-Identifier: GPL-2.0-or-later

"""Submit a version of an existing plugin to the official repository."""

import os
from collections.abc import Callable
from hashlib import sha256
from http.client import HTTPException, HTTPSConnection
from urllib.parse import quote
from uuid import uuid4

from ..validation.check import Artifact
from .errors import PublicationError


def _request(
    path: str, body: bytes | None = None, headers: dict | None = None
) -> int:
    connection = HTTPSConnection("plugins.qgis.org", timeout=60)
    try:
        connection.request(
            "GET" if body is None else "POST", path, body, headers or {}
        )
        return connection.getresponse().status
    except (HTTPException, OSError) as exc:
        raise PublicationError("QGIS repository request failed") from exc
    finally:
        connection.close()


def _download_digest(version: str) -> str:
    connection = HTTPSConnection("plugins.qgis.org", timeout=60)
    try:
        connection.request("GET", version + "download/")
        response = connection.getresponse()
        if response.status != 200:
            raise PublicationError(
                "QGIS download unavailable; check validation"
            )
        data = response.read(25_000_001)
        if len(data) > 25_000_000 or not data.startswith(b"PK\x03\x04"):
            raise PublicationError(
                "Unexpected QGIS download; cannot compare ZIP"
            )
        return sha256(data).hexdigest()
    except (HTTPException, OSError) as exc:
        raise PublicationError("Cannot verify QGIS download") from exc
    finally:
        connection.close()


def prepare_qgis(artifact: Artifact) -> Callable[[], None] | None:
    plugin = f"/plugins/{artifact.package}/"
    version = f"{plugin}version/{quote(artifact.version, safe='')}/"
    if _request(plugin) != 200:
        raise PublicationError("Expected an existing QGIS plugin")
    status = _request(version)
    if status == 200:
        digest = _download_digest(version)
        if digest == artifact.digest:
            return None
        raise PublicationError(
            f"QGIS version differs; remote SHA-256: {digest}"
        )
    if status != 404:
        raise PublicationError("Could not check QGIS version")
    token = os.environ.get("QGIS_PLUGIN_TOKEN")
    if not token:
        raise PublicationError(
            "Set QGIS_PLUGIN_TOKEN to a plugin access token"
        )

    def upload() -> None:
        payload = artifact.path.read_bytes()
        if sha256(payload).hexdigest() != artifact.digest:
            raise PublicationError("Archive changed after review")
        boundary = uuid4().hex
        fields = (
            (
                f"--{boundary}\r\n"
                'Content-Disposition: form-data; name="experimental"\r\n\r\n'
                f"{str(artifact.experimental).lower()}\r\n"
            )
            if artifact.experimental
            else ""
        )
        prefix = (
            f"{fields}--{boundary}\r\n"
            'Content-Disposition: form-data; name="package"; '
            f'filename="{artifact.package}-{artifact.version}.zip"\r\n'
            "Content-Type: application/zip\r\n\r\n"
        )
        body = prefix.encode() + payload + f"\r\n--{boundary}--\r\n".encode()
        status = _request(
            f"/plugins/api/{artifact.package}/version/add/",
            body,
            {
                "Authorization": f"Bearer {token}",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
        )
        if status not in (201, 302, 303) or _request(version) != 200:
            raise PublicationError("QGIS submission not confirmed")

    return upload
