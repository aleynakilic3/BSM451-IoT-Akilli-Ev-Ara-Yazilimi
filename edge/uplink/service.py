"""Buluta aktarım servisi (#8): edge'de arka planda çalışan iki döngü.

| Döngü          | Sıklık                       | Ne yapar                                                 |
|----------------|------------------------------|----------------------------------------------------------|
| veri döngüsü   | UPLINK_INTERVAL_SEC (10 sn)  | outbox'a topla -> sırayla POST /ingest/batch             |
| komut döngüsü  | 2 sn                         | GET /commands/pending -> yerel kuyruğa koy; durum değişince POST /commands/{id}/status |

Komutun yolu (CONTRACTS.md bölüm 8):
    panel POST /commands -> bulut (pending) -> bu döngü çeker -> edge kuyruğu (pending)
    -> MQTT/HTTP adaptörü cihaza gönderir (sent) -> cihaz ACK (acked / failed)
    -> bu döngü her değişikliği buluta bildirir -> panel görür

edge/main.py başlatır:
    uplink = Uplink.from_env(core.get())      # EDGE_SECRET yoksa None (aktarım kapalı)
    await uplink.start() ... await uplink.stop()
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3

from common.models import Command
from edge.core import Edge
from edge.uplink.client import CloudClient, CloudRejected, CloudUnavailable
from edge.uplink.outbox import Outbox

logger = logging.getLogger("iot.edge.uplink")

COMMAND_POLL_SEC = 2


class Uplink:
    def __init__(self, edge: Edge, client: CloudClient, interval: float = 10) -> None:
        self.edge = edge
        self.client = client
        self.interval = interval
        self.outbox = Outbox(edge.db, client.edge_id)
        self.online: bool | None = None       # buluta en son ulaşabildik mi (günlüğü sade tutmak için)
        self._tasks: list[asyncio.Task] = []

    @classmethod
    def from_env(cls, edge: Edge) -> Uplink | None:
        secret = os.getenv("EDGE_SECRET")
        if not secret:
            logger.warning("EDGE_SECRET yok: buluta aktarım kapalı (yalnızca yerel kayıt)")
            return None
        client = CloudClient(os.getenv("API_BASE_URL", "http://localhost:8000"),
                             os.getenv("EDGE_ID", "edge-01"), secret)
        return cls(edge, client, float(os.getenv("UPLINK_INTERVAL_SEC", "10")))

    async def start(self) -> None:
        await self.outbox.setup()
        self._tasks = [asyncio.create_task(self._loop(self.sync_once, self.interval)),
                       asyncio.create_task(self._loop(self.commands_once, COMMAND_POLL_SEC))]
        logger.info("buluta aktarım başladı: %s (her %g sn)", self.client.base_url, self.interval)

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.client.close()

    async def _loop(self, step, every: float) -> None:
        while True:
            try:
                await step()
                self._set_online(True)
            except CloudUnavailable as exc:
                self._set_online(False, str(exc))
            except Exception:
                logger.exception("aktarım hatası")
            await asyncio.sleep(every)

    def _set_online(self, ok: bool, why: str = "") -> None:
        if ok != self.online:
            if ok:
                logger.info("buluta bağlanıldı")
            else:
                logger.warning("buluta ulaşılamıyor (%s); veri outbox'ta bekleyecek", why)
        self.online = ok

    # --- veri ---------------------------------------------------------------------------
    async def sync_once(self) -> int:
        """Topla + gönder. Gönderilen parti sayısını döndürür."""
        await self.outbox.collect()
        return await self.flush()

    async def flush(self) -> int:
        sent = 0
        while batches := await self.outbox.waiting():
            for outbox_id, payload in batches:
                try:
                    res = await self.client.send_batch(json.loads(payload))
                except CloudUnavailable:
                    await self.outbox.mark(outbox_id, 0)      # bekliyor kalsın, sonra tekrar
                    raise
                except CloudRejected as exc:
                    await self.outbox.mark(outbox_id, -1)     # hatalı parti kuyruğu tıkamasın
                    logger.error("bulut partiyi reddetti (outbox %d): %s", outbox_id, exc)
                    continue
                await self.outbox.mark(outbox_id, 1)
                sent += 1
                logger.debug("parti %d gönderildi: %s", outbox_id, res)
        if sent:
            await self.outbox.cleanup()
        return sent

    # --- komutlar -------------------------------------------------------------------------
    async def commands_once(self) -> None:
        await self.pull_commands()
        await self.report_commands()

    async def pull_commands(self) -> int:
        """Buluttaki bekleyen komutları edge kuyruğuna koyar (aynı id ikinci kez alınmaz)."""
        db = self.edge.db.db
        added = 0
        for c in (Command(**x) for x in await self.client.pending_commands()):
            async with db.execute("SELECT 1 FROM uplink_commands WHERE id=?", (c.id,)) as cur:
                if await cur.fetchone():
                    continue                               # zaten alındı, edge kuyruğunda
            try:
                await self.edge.enqueue_command(c.device_id, c.command, c.value, cmd_id=c.id)
            except (ValueError, sqlite3.IntegrityError) as exc:
                detail = "edge'de aynı numaralı komut var" if isinstance(exc, sqlite3.IntegrityError) else str(exc)
                await self.client.report_status(c.id, "failed", detail)
                logger.warning("buluttan gelen komut %d reddedildi: %s", c.id, detail)
                continue
            await db.execute("INSERT INTO uplink_commands (id, reported) VALUES (?, 'pending')", (c.id,))
            await db.commit()
            added += 1
            logger.info("buluttan komut %d alındı: %s %s=%d", c.id, c.device_id, c.command, c.value)
        return added

    async def report_commands(self) -> int:
        """Durumu değişen (sent / acked / failed) komutları buluta bildirir."""
        db = self.edge.db.db
        async with db.execute(
                "SELECT c.id, c.status, c.detail FROM commands c JOIN uplink_commands u ON u.id = c.id "
                "WHERE c.status != u.reported ORDER BY c.id") as cur:
            changed = [tuple(r) async for r in cur]
        for cmd_id, status, detail in changed:
            try:
                await self.client.report_status(cmd_id, status, detail)
            except CloudRejected as exc:              # ör. bulutta silinmiş: bir daha deneme
                logger.warning("komut %d durumu bildirilemedi: %s", cmd_id, exc)
            await db.execute("UPDATE uplink_commands SET reported=? WHERE id=?", (status, cmd_id))
            await db.commit()
        return len(changed)
