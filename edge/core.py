"""Edge çekirdeği (#6): çöz/doğrula, replay koruması, SQLite'a yazma, komut kuyruğu.

CONTRACTS.md bölüm 3, 8, 9 ve 11. Tüm adaptörler (MQTT, HTTP, BLE) paketleri buraya verir;
adaptörler şifre çözmez, veritabanına dokunmaz.

Adaptörlerin kullandığı iki fonksiyon (sözleşme, bölüm 9):

    status = await core.ingest(paket, "mqtt")              # "ok" | "bad_format" | ... | "replay"
    status = await core.ingest(paket, "http", "ack")
    paket  = await core.next_command("pl01")               # bytes ya da None

Edge'i başlatan kod (edge/main.py) önce `await core.init()`, kapanışta `await core.close()` çağırır.

Kabul kuralları (bölüm 3), bu sırayla:
    1. parse_header() hata vermez            değilse bad_format
    2. cihaz kayıtlı ve anahtarı var          değilse unknown_device
    3. open() tag'i doğrular                  değilse bad_tag
    4. sayaç > son_sayaç ve |şimdi-zaman|≤60  değilse replay
    5. kabul: son_sayaç = sayaç (tag doğrulanmadan sayaç asla güncellenmez)
Reddedilen her paket security_events tablosuna yazılır.

İşleme (#10, bölüm 10): kabul edilen her telemetri Processor.process()'ten geçer (filtre, dakika
özeti, kurallar, z-skoru). Sonuç SQLite'a yazılır; outbox oradan alıp buluta taşır.
Açık kalan dakika özetlerini edge/main.py her 10 sn'de `await core.flush()` ile kapatır.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
import uuid
from collections.abc import Callable

from common.crypto import envelope
from common.devices import CMD_COUNTER_BASE, DEVICES, REPLAY_WINDOW_SEC, device_key
from common.models import Aggregate, Alert, Command, IngestStatus, SecurityEvent
from edge.processing.processor import Processor
from edge.storage.db import EdgeDB

logger = logging.getLogger("iot.edge.core")

ACK_TIMEOUT_SEC = 30            # bölüm 8: 30 sn içinde ACK gelmezse komut "failed"


def load_keys() -> dict[str, bytes]:
    """.env'deki KEY_<ID> satırlarından cihaz anahtarları. Eksik olan cihaz atlanır (uyarı yazılır)."""
    keys: dict[str, bytes] = {}
    for dev_id in DEVICES:
        try:
            keys[dev_id] = device_key(dev_id)
        except (KeyError, ValueError) as exc:
            logger.warning("%s anahtarı yüklenemedi, paketleri unknown_device sayılacak: %s", dev_id, exc)
    return keys


class Edge:
    """Edge'in durumu: anahtarlar, son sayaçlar, komut sayacı, işleme modülü ve veritabanı."""

    def __init__(self, db: EdgeDB, keys: dict[str, bytes],
                 clock: Callable[[], float] = time.time) -> None:
        self.db = db
        self.keys = keys
        self.clock = clock
        self.last_counter: dict[str, int] = {}
        # Komut yönünün sayacı (bölüm 3): en üst bit 1, ms zamanından başlar, her komutta +1.
        self.cmd_counter = CMD_COUNTER_BASE + int(clock() * 1000)
        # İşleme modülü (#7, Aleyna): durumu (son değerler, açık dakikalar, z-skoru penceresi) bellekte.
        self.processor = Processor()
        # Doğrula -> sayacı güncelle adımı bölünmemeli: aynı paketin iki kopyası
        # (ör. QoS 1 tekrarı) aynı anda gelirse yalnızca biri kabul edilsin.
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        await self.db.connect()
        self.last_counter = await self.db.last_counters()
        logger.info("edge çekirdeği hazır: %d cihaz anahtarı, veritabanı %s", len(self.keys), self.db.path)

    def now(self) -> int:
        return int(self.clock())

    # --- gelen paketler ----------------------------------------------------------------
    async def ingest(self, packet: bytes, protocol: str, kind: str = "telemetry") -> IngestStatus:
        async with self._lock:
            status, header, payload, detail = self._verify(bytes(packet))
            if status != "ok":
                await self._reject(status, protocol, header.device_id if header else None, detail)
                return status
            # 5. kabul: sayaç ilerler (tag doğrulandıktan ve replay kontrolünden sonra)
            self.last_counter[header.device_id] = header.counter
            await self.db.mark_accepted(header.device_id, header.counter, self.now())

            if kind == "ack":
                await self._handle_ack(header, payload)
            else:
                await self._handle_telemetry(header, payload)
            await self.db.commit()
        return "ok"

    def _verify(self, packet: bytes):
        """(durum, başlık, payload, ayrıntı). Veritabanına dokunmaz."""
        # 1. biçim
        try:
            header = envelope.parse_header(packet)
        except envelope.EnvelopeFormatError as exc:
            return "bad_format", None, None, str(exc)
        # 2. kayıtlı cihaz
        key = self.keys.get(header.device_id)
        if header.device_id not in DEVICES or key is None:
            return "unknown_device", header, None, f"kayıtsız cihaz {header.device_id!r}"
        # 3. tag
        try:
            header, payload = envelope.open(key, packet)
        except envelope.EnvelopeAuthError:
            return "bad_tag", header, None, f"tag doğrulanamadı (sayaç={header.counter})"
        except envelope.EnvelopeFormatError as exc:
            return "bad_format", header, None, str(exc)
        if not isinstance(payload, dict):
            return "bad_format", header, None, "içerik JSON nesnesi değil"
        # 4. replay: sayaç ve zaman penceresi
        last = self.last_counter.get(header.device_id, -1)
        if header.counter <= last:
            return "replay", header, None, f"sayaç {header.counter} <= son kabul {last}"
        skew = abs(self.now() - header.timestamp)
        if skew > REPLAY_WINDOW_SEC:
            return "replay", header, None, f"zaman farkı {skew} sn > {REPLAY_WINDOW_SEC} sn"
        return "ok", header, payload, ""

    async def _reject(self, kind: str, protocol: str, device_id: str | None, detail: str) -> None:
        logger.warning("REDDEDİLDİ %s [%s] cihaz=%s: %s", kind, protocol, device_id, detail)
        await self.db.add_security_event(SecurityEvent(
            id=uuid.uuid4().hex, ts=self.now(), device_id=device_id, kind=kind,
            protocol=protocol if protocol in ("mqtt", "http", "ble") else "mqtt", detail=detail,
        ))

    async def _handle_telemetry(self, header: envelope.Header, payload: dict) -> None:
        """Doğrulanmış telemetri -> process() -> SQLite (ölçüm, kapanan dakika özeti, alarm)."""
        out = self.processor.process(header.device_id, header.counter, header.timestamp, payload)
        await self.db.add_readings(out.readings)         # deadband'den geçenler + aralık dışı
        await self.db.add_aggregates(out.aggregates)     # yeni dakikaya geçince kapanan özetler
        for alert in out.alerts:                          # temp_high, hr_high, night_intrusion, anomaly
            await self.db.add_alert(alert)
            logger.warning("ALARM %s [%s] %s", alert.rule, alert.level, alert.message)
        logger.info("kabul %s sayaç=%d %s", header.device_id, header.counter, payload)

    async def flush(self) -> list[Aggregate]:
        """Şimdiki dakikadan önceki açık dakika özetlerini kapatıp kaydeder (bölüm 10: her 10 sn).

        Bir sensör susarsa onun son dakikası process() ile hiç kapanmaz; flush() bunu kapatır.
        """
        async with self._lock:
            aggregates = self.processor.flush(self.now())
            await self.db.add_aggregates(aggregates)
            await self.db.commit()
        if aggregates:
            logger.info("%d dakika özeti kapatıldı", len(aggregates))
        return aggregates

    async def _handle_ack(self, header: envelope.Header, payload: dict) -> None:
        cmd_id, ok = payload.get("id"), payload.get("ok")
        cmd = await self.db.command(cmd_id) if isinstance(cmd_id, int) else None
        if cmd is None or cmd.device_id != header.device_id:
            logger.warning("ACK eşleşmedi: %s komut id=%r", header.device_id, cmd_id)
            return
        if cmd.status != "sent":
            logger.warning("ACK geç geldi: komut %d zaten %s", cmd.id, cmd.status)
            return
        if ok is True:
            await self.db.update_command(cmd.id, "acked", None, self.now())
            logger.info("komut %d onaylandı (%s %s=%d)", cmd.id, cmd.device_id, cmd.command, cmd.value)
        else:
            err = str(payload.get("err") or "cihaz reddetti")
            await self.db.update_command(cmd.id, "failed", err, self.now())
            logger.warning("komut %d başarısız: %s", cmd.id, err)

    # --- durum (MQTT status topic'i) ---------------------------------------------------
    async def set_status(self, device_id: str, status: str) -> None:
        """Cihazın online/offline durumu (şifresiz status mesajından). Online→offline'da alarm."""
        if device_id not in DEVICES or status not in ("online", "offline"):
            logger.debug("geçersiz durum mesajı: %s %r", device_id, status)
            return
        previous = await self.db.set_status(device_id, status)
        if status == "offline" and previous == "online":
            name = DEVICES[device_id].name
            await self.db.add_alert(Alert(
                id=uuid.uuid4().hex, device_id=device_id, ts=self.now(), rule="offline",
                level="warning", message=f"{name} ({device_id}) çevrimdışı"))
        if previous != status:
            logger.info("durum %s: %s -> %s", device_id, previous, status)

    # --- komutlar ----------------------------------------------------------------------
    async def enqueue_command(self, device_id: str, command: str, value: int,
                              cmd_id: int | None = None) -> Command:
        """Komutu 'pending' olarak kuyruğa koyar. Cihaz/komut/değer geçersizse ValueError."""
        dev = DEVICES.get(device_id)
        if dev is None:
            raise ValueError(f"bilinmeyen cihaz: {device_id}")
        spec = next((c for c in dev.commands if c.name == command), None)
        if spec is None:
            raise ValueError(f"{device_id} '{command}' komutunu almaz")
        if isinstance(value, bool) or not isinstance(value, int) or not spec.min <= value <= spec.max:
            raise ValueError(f"{command} değeri {spec.min}..{spec.max} arasında tam sayı olmalı")
        return await self.db.add_command(device_id, command, value, cmd_id, self.now())

    async def next_command(self, device_id: str) -> bytes | None:
        """Bekleyen ilk komutu cihazın anahtarıyla şifreler, 'sent' yapar ve zarfı döndürür."""
        key = self.keys.get(device_id)
        if key is None:
            return None
        async with self._lock:
            cmd = await self.db.first_pending(device_id)
            if cmd is None:
                return None
            self.cmd_counter += 1
            packet = envelope.seal(key, device_id, self.cmd_counter,
                                   {"id": cmd.id, "c": cmd.command, "v": cmd.value},
                                   timestamp=self.now())
            await self.db.update_command(cmd.id, "sent", None, self.now())
        logger.info("komut %d gönderildi: %s %s=%d", cmd.id, device_id, cmd.command, cmd.value)
        return packet

    async def expire_commands(self) -> list[Command]:
        """ACK_TIMEOUT_SEC içinde ACK gelmeyen 'sent' komutları 'failed' yapar."""
        stale = await self.db.stale_sent(self.now() - ACK_TIMEOUT_SEC)
        for cmd in stale:
            await self.db.update_command(cmd.id, "failed", "zaman aşımı", self.now())
            logger.warning("komut %d zaman aşımı (%s)", cmd.id, cmd.device_id)
        return stale


# --- Modül düzeyi arayüz (adaptörler bunu kullanır) ------------------------------------

_edge: Edge | None = None


def get() -> Edge:
    if _edge is None:
        raise RuntimeError("edge çekirdeği başlatılmadı: önce 'await core.init()'")
    return _edge


async def init(db_path: str | None = None, keys: dict[str, bytes] | None = None,
               clock: Callable[[], float] = time.time) -> Edge:
    """Çekirdeği başlatır. db_path verilmezse EDGE_DB_PATH (vars. edge.db), keys verilmezse .env."""
    global _edge
    if _edge is not None:
        await close()
    db = EdgeDB(db_path or os.getenv("EDGE_DB_PATH", "edge.db"))
    edge = Edge(db, load_keys() if keys is None else keys, clock)
    await edge.start()
    _edge = edge
    return edge


async def close() -> None:
    global _edge
    if _edge is not None:
        await _edge.db.close()
        _edge = None


async def ingest(packet: bytes, protocol: str, kind: str = "telemetry") -> IngestStatus:
    """protocol: "mqtt" | "http" | "ble";  kind: "telemetry" | "ack". Bkz. CONTRACTS.md bölüm 9."""
    return await get().ingest(packet, protocol, kind)


async def next_command(device_id: str) -> bytes | None:
    """Cihaz için bekleyen ilk komutun şifreli zarfı; yoksa None. Döndürülen komut 'sent' olur."""
    return await get().next_command(device_id)


async def set_status(device_id: str, status: str) -> None:
    await get().set_status(device_id, status)


async def enqueue_command(device_id: str, command: str, value: int,
                          cmd_id: int | None = None) -> Command:
    return await get().enqueue_command(device_id, command, value, cmd_id)


async def expire_commands() -> list[Command]:
    return await get().expire_commands()


async def flush() -> list[Aggregate]:
    """Açık dakika özetlerini kapatır; edge/main.py her FLUSH_SEC (10 sn) çağırır."""
    return await get().flush()
