"""Edge HTTP adaptörü (#11): akıllı priz (pl01) bu uçlarla konuşur.

CONTRACTS.md bölüm 6 ve 9. Adaptör yalnızca zarf baytlarını taşır:
şifre çözmez, veritabanına dokunmaz; doğrulamayı edge çekirdeği (edge/core.py) yapar.

edge/main.py içinde:

    from edge.adapters import http_adapter
    app.include_router(http_adapter.router)

| Yöntem ve yol         | Gövde        | Yanıt                                           |
|-----------------------|--------------|-------------------------------------------------|
| POST /ingest/http     | telemetri    | 204 / 400 / 401 / 404 / 409, 1024 bayttan büyükse 413 |
| POST /ack/http        | ACK zarfı    | aynı kodlar                                     |
| GET  /cmd/{device_id} | -            | 200 + komut zarfı ya da 204 (bekleyen komut yok) |
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Request, Response

from edge import core

logger = logging.getLogger("iot.edge.http")

router = APIRouter(tags=["http-priz"])

MAX_BODY = 1024          # bayt; büyük gövde 413
OCTET = "application/octet-stream"

# core.ingest() sonucu -> HTTP kodu (CONTRACTS.md bölüm 6)
CODES: dict[str, int] = {
    "ok": 204,
    "bad_format": 400,
    "bad_tag": 401,
    "unknown_device": 404,
    "replay": 409,
}


class BodyTooLarge(Exception):
    pass


async def _read_body(request: Request) -> bytes:
    """Gövdeyi en fazla MAX_BODY bayt okur; aşılırsa BodyTooLarge.

    Content-Length'e güvenmeden akıştan okur, böylece büyük gövde belleğe alınmaz.
    """
    length = request.headers.get("content-length")
    if length is not None and length.isdigit() and int(length) > MAX_BODY:
        raise BodyTooLarge
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY:
            raise BodyTooLarge
        chunks.append(chunk)
    return b"".join(chunks)


async def _ingest(request: Request, kind: str) -> Response:
    try:
        body = await _read_body(request)
    except BodyTooLarge:
        logger.warning("HTTP %s: gövde %d bayttan büyük, reddedildi", kind, MAX_BODY)
        return Response(status_code=413)
    status = await core.ingest(body, "http", kind)
    code = CODES.get(status)
    if code is None:
        # Sözleşme dışı bir sonuç: çekirdekte hata var demektir.
        logger.error("core.ingest beklenmeyen sonuç döndürdü: %r", status)
        return Response(status_code=500)
    if code != 204:
        logger.info("HTTP %s reddedildi: %s (%d)", kind, status, code)
    return Response(status_code=code)


@router.post("/ingest/http", status_code=204)
async def ingest_http(request: Request) -> Response:
    """Prizden gelen telemetri zarfı (ham bayt, application/octet-stream)."""
    return await _ingest(request, "telemetry")


@router.post("/ack/http", status_code=204)
async def ack_http(request: Request) -> Response:
    """Prizden gelen komut onayı (ACK) zarfı."""
    return await _ingest(request, "ack")


@router.get("/cmd/{device_id}")
async def get_command(device_id: str) -> Response:
    """Cihaz için bekleyen ilk komut: 200 + zarf, yoksa 204. Her çağrıda en fazla bir komut."""
    packet = await core.next_command(device_id)
    if packet is None:
        return Response(status_code=204)
    return Response(content=packet, media_type=OCTET)
