"""Bulut API istemcisi (#8): edge'in buluta HTTPS + JWT ile konuştuğu tek yer.

    client = CloudClient("https://iot-api.onrender.com", "edge-01", EDGE_SECRET)
    await client.send_batch({...})            # POST /ingest/batch
    await client.pending_commands()           # GET  /commands/pending
    await client.report_status(17, "acked")   # POST /commands/17/status
    await client.close()

Token yoksa ya da süresi dolmak üzereyse önce POST /auth/token ile alınır. API 401 dönerse
(ör. JWT_SECRET değişti) bir kez yeniden giriş yapılıp istek tekrarlanır.
Ağ hatası, 5xx ya da giriş reddi: CloudUnavailable (veri outbox'ta kalır, sonra tekrar denenir).
Diğer 4xx: CloudRejected (istek hatalı, tekrar denemenin anlamı yok).
"""
from __future__ import annotations

import time

import httpx

# Render'ın ücretsiz sürümü 15 dk boşta kalınca uyur; ilk istek ~1 dk sürebilir.
TIMEOUT_SEC = 60


class CloudUnavailable(Exception):
    """Bulut şu an ulaşılamıyor (internet yok, Render uyanıyor, 5xx). Sonra tekrar dene."""


class CloudRejected(Exception):
    """Bulut isteği reddetti (4xx). Aynı isteği tekrar göndermek işe yaramaz."""

    def __init__(self, status: int, detail: str):
        super().__init__(f"{status}: {detail}")
        self.status = status


class CloudClient:
    def __init__(self, base_url: str, edge_id: str, secret: str,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.edge_id = edge_id
        self._secret = secret
        self._http = httpx.AsyncClient(base_url=self.base_url, timeout=TIMEOUT_SEC,
                                       transport=transport)
        self._token: str | None = None
        self._token_until = 0.0

    async def close(self) -> None:
        await self._http.aclose()

    # --- giriş ----------------------------------------------------------------------------
    async def login(self) -> None:
        r = await self._send("POST", "/auth/token",
                             json={"username": self.edge_id, "password": self._secret})
        if r.status_code != 200:
            # Veri hatalı değil, ayar hatalı: outbox'taki veri silinmesin, düzelince gönderilsin.
            raise CloudUnavailable(f"edge girişi reddedildi (HTTP {r.status_code}): "
                                   "EDGE_ID / EDGE_SECRET bulutla aynı mı?")
        body = r.json()
        self._token = body["access_token"]
        # süresi dolmadan 30 sn önce yenile
        self._token_until = time.time() + body["expires_in"] - 30

    async def _send(self, method: str, path: str, **kwargs) -> httpx.Response:
        try:
            r = await self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise CloudUnavailable(f"{method} {path}: {exc.__class__.__name__}") from exc
        if r.status_code >= 500:
            raise CloudUnavailable(f"{method} {path}: HTTP {r.status_code}")
        return r

    async def _request(self, method: str, path: str, json: dict | None = None):
        for attempt in (1, 2):
            if self._token is None or time.time() >= self._token_until:
                await self.login()
            r = await self._send(method, path, json=json,
                                 headers={"Authorization": f"Bearer {self._token}"})
            if r.status_code == 401 and attempt == 1:
                self._token = None          # token geçersiz: yeniden giriş yapıp bir kez daha dene
                continue
            if r.status_code == 401:
                raise CloudUnavailable(f"{method} {path}: token yeniden alındı ama yine 401")
            if r.status_code >= 400:
                raise CloudRejected(r.status_code, r.text[:200])
            return r.json()

    # --- uç noktalar (CONTRACTS.md bölüm 12, rol "edge") ---------------------------------
    async def send_batch(self, batch: dict) -> dict:
        return await self._request("POST", "/ingest/batch", batch)

    async def pending_commands(self) -> list[dict]:
        return await self._request("GET", "/commands/pending")

    async def report_status(self, cmd_id: int, status: str, detail: str | None = None) -> dict:
        return await self._request("POST", f"/commands/{cmd_id}/status",
                                   {"status": status, "detail": detail})
