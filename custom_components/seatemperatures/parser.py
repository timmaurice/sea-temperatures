from __future__ import annotations

import posixpath
from urllib.parse import unquote, urlsplit


def validate_location_path(path: str) -> str:
    """Validate and normalize a location path of the former data source."""
    if not isinstance(path, str) or not path.strip():
        raise ValueError("Location path is empty")

    parts = urlsplit(path.strip())
    if parts.scheme or parts.netloc or parts.query or parts.fragment:
        raise ValueError("Location path must be a relative path")

    decoded_path = unquote(parts.path)
    if not decoded_path.startswith("/"):
        raise ValueError("Location path must start with '/'")

    if "\\" in decoded_path:
        raise ValueError("Location path must not contain backslashes")

    segments = [segment for segment in decoded_path.split("/") if segment]
    if not segments:
        raise ValueError("Location path must contain at least one segment")

    if any(segment in {".", ".."} for segment in segments):
        raise ValueError("Location path must not contain path traversal")

    normalized = posixpath.normpath("/" + "/".join(segments))
    return f"{normalized}/"
