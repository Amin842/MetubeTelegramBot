"""Read-only HTTP server for completed files in the MeTube download directory."""

from __future__ import annotations

import hashlib
import hmac
import logging
import mimetypes
import os
import re
import time
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from aiohttp import web


logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
LOGGER = logging.getLogger("metube_download_server")
DOWNLOAD_ROOT = Path(os.getenv("DOWNLOAD_DIR", "/downloads")).resolve()
DOWNLOAD_LINK_TTL_SECONDS = 24 * 60 * 60


def download_link_secret() -> bytes:
    secret = os.getenv("DOWNLOAD_LINK_SECRET", "").strip().encode("utf-8")
    if len(secret) < 32:
        raise RuntimeError("DOWNLOAD_LINK_SECRET deve ter pelo menos 32 bytes aleatórios.")
    return secret


def valid_download_token(relative_name: str, request: web.Request) -> bool:
    expires_raw = request.query.get("expires", "")
    token = request.query.get("token", "")
    if not re.fullmatch(r"[0-9]{10,12}", expires_raw) or not re.fullmatch(r"[0-9a-f]{64}", token):
        return False

    expires = int(expires_raw)
    now = int(time.time())
    if expires <= now or expires > now + DOWNLOAD_LINK_TTL_SECONDS + 60:
        return False

    payload = f"download-v1\n{expires}\n{relative_name}".encode("utf-8")
    expected = hmac.new(download_link_secret(), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, token)


async def health(request: web.Request) -> web.Response:
    expected = download_link_secret()
    supplied = request.headers.get("X-Download-Health-Token", "").encode("utf-8")
    if not hmac.compare_digest(expected, supplied):
        raise web.HTTPNotFound()
    return web.json_response({"status": "ok"})


async def download(request: web.Request) -> web.StreamResponse:
    relative_name = request.match_info.get("path", "")
    relative_path = PurePosixPath(relative_name)
    if (
        not relative_name
        or relative_path.is_absolute()
        or ".." in relative_path.parts
        or "\\" in relative_name
    ):
        raise web.HTTPNotFound()
    canonical_name = relative_path.as_posix()
    if not valid_download_token(canonical_name, request):
        raise web.HTTPNotFound()

    target = (DOWNLOAD_ROOT / Path(*PurePosixPath(canonical_name).parts)).resolve()
    try:
        target.relative_to(DOWNLOAD_ROOT)
    except ValueError:
        raise web.HTTPNotFound() from None
    if not target.is_file():
        raise web.HTTPNotFound()

    content_type, _ = mimetypes.guess_type(target.name)
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(target.name)}",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
        "Referrer-Policy": "no-referrer",
        "X-Robots-Tag": "noindex, nofollow",
    }
    response = web.FileResponse(target, headers=headers)
    if content_type:
        response.content_type = content_type
    return response


def main() -> None:
    download_link_secret()
    if not DOWNLOAD_ROOT.is_dir():
        raise RuntimeError(f"Pasta de downloads não encontrada: {DOWNLOAD_ROOT}")
    app = web.Application(client_max_size=1024)
    app.router.add_get("/healthz", health)
    app.router.add_get("/files/{path:.*}", download, allow_head=True)
    web.run_app(
        app,
        host=os.getenv("HTTP_HOST", "0.0.0.0"),
        port=int(os.getenv("HTTP_CONTAINER_PORT", "8080")),
        access_log=LOGGER,
        access_log_format="%a %t %s %b",
    )


if __name__ == "__main__":
    main()
