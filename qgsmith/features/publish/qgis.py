"""Submit a version of an existing plugin to the official repository."""

import os
from collections.abc import Callable
from hashlib import sha256
from http.client import HTTPException, HTTPSConnection
from urllib.parse import quote
from uuid import uuid4

from qgsmith.features.check import Artifact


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
        raise RuntimeError("QGIS repository request failed") from exc
    finally:
        connection.close()


def prepare_qgis(artifact: Artifact) -> Callable[[], None]:
    token = os.environ.get("QGIS_PLUGIN_TOKEN")
    if not token:
        raise RuntimeError("Set QGIS_PLUGIN_TOKEN to a plugin access token")
    plugin = f"/plugins/{artifact.package}/"
    version = f"{plugin}version/{quote(artifact.version, safe='')}/"
    if _request(plugin) != 200:
        raise RuntimeError("Expected an existing QGIS plugin")
    if _request(version) != 404:
        raise RuntimeError(
            "QGIS version already exists or could not be checked"
        )

    def upload() -> None:
        payload = artifact.path.read_bytes()
        if sha256(payload).hexdigest() != artifact.digest:
            raise RuntimeError("Archive changed after review")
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
            raise RuntimeError("QGIS submission not confirmed")

    return upload
