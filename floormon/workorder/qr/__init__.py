"""QR codes that point at a device page (T-27, AF §5.17).  The code holds only an address, `<base>/d/<device_id>`: it is not a key.  Opening it needs
a sign-in like any other page, and the page checks the role again on the server."""
from __future__ import annotations

import io
import re
from urllib.parse import urlsplit

ID = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


class QrError(ValueError):
    pass


def device_path(device_id: object) -> str:
    if not isinstance(device_id, str) or not ID.fullmatch(device_id) or device_id.strip(".") == "":
        raise QrError("bad_device_id")
    return f"/d/{device_id}"


def device_url(base: str, device_id: object) -> str:
    parts = urlsplit(base)
    if parts.scheme not in ("http", "https") or not parts.netloc or parts.path not in ("", "/") or parts.query or parts.fragment or parts.username:
        raise QrError("bad_base")
    return f"{parts.scheme}://{parts.netloc}{device_path(device_id)}"


def svg(url: str) -> str:
    import segno
    out = io.BytesIO()
    segno.make(url, error="m").save(out, kind="svg", xmldecl=False, nl=False, scale=6, border=2, dark="#000000", light="#ffffff")
    return out.getvalue().decode("utf-8")
