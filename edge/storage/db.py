"""Edge'in yerel SQLite veritabanı (#6). aiosqlite ile async erişim.

Tablolar CONTRACTS.md bölüm 11'deki alanlarla aynıdır. Ek olarak `devices` tablosunda
`last_counter` (replay koruması için son kabul edilen sayaç) tutulur; böylece edge yeniden
başlasa bile eski bir paket tekrar kabul edilmez.

Bu modül yalnızca okur/yazar: doğrulama ve karar `edge/core.py`'dedir.

    db = EdgeDB("edge.db")
    await db.connect()          # tabloları oluşturur, cihaz defterini yazar
    ...
    await db.close()
"""
from __future__ import annotations

import json
import time

import aiosqlite

from common.devices import DEVICES
from common.models import Aggregate, Alert, Command, Device, Reading, SecurityEvent, reading_hash

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    room         TEXT NOT NULL,
    protocol     TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'unknown',
    last_seen    INTEGER,
    last_counter INTEGER,              -- replay koruması: son kabul edilen sayaç
    commands     TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS readings (
    id        TEXT PRIMARY KEY,        -- "<cihaz>:<sayaç>:<metrik>"
    device_id TEXT NOT NULL,
    ts        INTEGER NOT NULL,
    metric    TEXT NOT NULL,
    value     REAL NOT NULL,
    flag      TEXT,
    hash      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_readings_dev_ts ON readings (device_id, metric, ts);

CREATE TABLE IF NOT EXISTS aggregates (
    device_id TEXT NOT NULL,
    minute    INTEGER NOT NULL,
    metric    TEXT NOT NULL,
    avg       REAL NOT NULL,
    min       REAL NOT NULL,
    max       REAL NOT NULL,
    count     INTEGER NOT NULL,
    PRIMARY KEY (device_id, minute, metric)
);

CREATE TABLE IF NOT EXISTS alerts (
    id        TEXT PRIMARY KEY,
    device_id TEXT NOT NULL,
    ts        INTEGER NOT NULL,
    rule      TEXT NOT NULL,
    level     TEXT NOT NULL,
    message   TEXT NOT NULL,
    resolved  INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS commands (
    id         INTEGER PRIMARY KEY,    -- bulut verirse onun id'si, yerelde otomatik
    device_id  TEXT NOT NULL,
    command    TEXT NOT NULL,
    value      INTEGER NOT NULL,
    status     TEXT NOT NULL DEFAULT 'pending',
    created_ts INTEGER NOT NULL,
    updated_ts INTEGER NOT NULL,
    detail     TEXT
);
CREATE INDEX IF NOT EXISTS ix_commands_dev_status ON commands (device_id, status);

CREATE TABLE IF NOT EXISTS security_events (
    id        TEXT PRIMARY KEY,
    ts        INTEGER NOT NULL,
    device_id TEXT,
    kind      TEXT NOT NULL,
    protocol  TEXT NOT NULL,
    detail    TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS outbox (    -- #8 (buluta aktarım) kullanır
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    payload  TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    sent     INTEGER NOT NULL DEFAULT 0
);
"""


class EdgeDB:
    """Tek bağlantılı, async SQLite deposu. Aynı anda tek bir edge süreci yazar."""

    def __init__(self, path: str = "edge.db") -> None:
        self.path = path
        self._db: aiosqlite.Connection | None = None

    # --- bağlantı ----------------------------------------------------------------------
    async def connect(self) -> None:
        self._db = await aiosqlite.connect(self.path)
        self._db.row_factory = aiosqlite.Row
        if self.path != ":memory:":
            # WAL: edge yazarken başka bir süreç (ör. python -m edge.inspect) okuyabilir.
            await self._db.execute("PRAGMA journal_mode=WAL")
        await self._db.executescript(SCHEMA)
        await self._sync_devices()
        await self._db.commit()

    async def close(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    @property
    def db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("veritabanı açık değil: önce connect()")
        return self._db

    async def _sync_devices(self) -> None:
        """common.devices.DEVICES'ı tabloya yazar; durum ve sayaç bilgisini korur."""
        for d in DEVICES.values():
            await self.db.execute(
                """INSERT INTO devices (id, name, room, protocol, commands) VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET name=excluded.name, room=excluded.room,
                       protocol=excluded.protocol, commands=excluded.commands""",
                (d.id, d.name, d.room, d.protocol, json.dumps([c.name for c in d.commands])),
            )

    # --- cihazlar ----------------------------------------------------------------------
    async def last_counters(self) -> dict[str, int]:
        """Her cihazın son kabul edilen sayacı (hiç paket gelmediyse listede yok)."""
        async with self.db.execute(
                "SELECT id, last_counter FROM devices WHERE last_counter IS NOT NULL") as cur:
            return {row["id"]: row["last_counter"] async for row in cur}

    async def mark_accepted(self, device_id: str, counter: int, seen: int) -> None:
        """Paket kabul edildi: sayaç ilerler, cihaz çevrimiçi sayılır."""
        await self.db.execute(
            "UPDATE devices SET last_counter=?, last_seen=?, status='online' WHERE id=?",
            (counter, seen, device_id),
        )

    async def set_status(self, device_id: str, status: str) -> str | None:
        """Durumu değiştirir, önceki durumu döndürür (cihaz yoksa None)."""
        async with self.db.execute("SELECT status FROM devices WHERE id=?", (device_id,)) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        await self.db.execute("UPDATE devices SET status=? WHERE id=?", (status, device_id))
        await self.db.commit()
        return row["status"]

    async def devices(self) -> list[Device]:
        async with self.db.execute("SELECT * FROM devices ORDER BY id") as cur:
            return [Device(id=r["id"], name=r["name"], room=r["room"], protocol=r["protocol"],
                           status=r["status"], last_seen=r["last_seen"],
                           commands=json.loads(r["commands"])) async for r in cur]

    # --- ölçümler, alarmlar, güvenlik olayları -------------------------------------------
    async def add_readings(self, readings: list[Reading]) -> int:
        """Ölçümleri hash'ini doldurarak yazar. Aynı id ikinci kez gelirse yok sayılır."""
        added = 0
        for r in readings:
            if not r.hash:
                r = r.model_copy(update={"hash": reading_hash(r)})
            cur = await self.db.execute(
                "INSERT OR IGNORE INTO readings (id, device_id, ts, metric, value, flag, hash) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (r.id, r.device_id, r.ts, r.metric, r.value, r.flag, r.hash),
            )
            added += cur.rowcount
        return added

    async def add_aggregates(self, aggregates: list[Aggregate]) -> int:
        """Dakika özetlerini yazar (#10). Aynı (cihaz, dakika, metrik) zaten varsa yok sayılır."""
        added = 0
        for a in aggregates:
            cur = await self.db.execute(
                "INSERT OR IGNORE INTO aggregates (device_id, minute, metric, avg, min, max, count) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (a.device_id, a.minute, a.metric, a.avg, a.min, a.max, a.count),
            )
            added += cur.rowcount
        return added

    async def aggregates(self, device_id: str | None = None, limit: int = 100) -> list[Aggregate]:
        sql, args = "SELECT * FROM aggregates", ()
        if device_id:
            sql, args = sql + " WHERE device_id=?", (device_id,)
        async with self.db.execute(sql + " ORDER BY minute, device_id, metric LIMIT ?",
                                   (*args, limit)) as cur:
            return [Aggregate(**dict(r)) async for r in cur]

    async def add_alert(self, a: Alert) -> None:
        await self.db.execute(
            "INSERT OR IGNORE INTO alerts (id, device_id, ts, rule, level, message, resolved) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (a.id, a.device_id, a.ts, a.rule, a.level, a.message, int(a.resolved)),
        )
        await self.db.commit()

    async def add_security_event(self, e: SecurityEvent) -> None:
        await self.db.execute(
            "INSERT INTO security_events (id, ts, device_id, kind, protocol, detail) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (e.id, e.ts, e.device_id, e.kind, e.protocol, e.detail),
        )
        await self.db.commit()

    async def commit(self) -> None:
        await self.db.commit()

    async def readings(self, device_id: str | None = None, limit: int = 100) -> list[Reading]:
        """En yeni `limit` ölçüm, yeniden eskiye."""
        sql, args = "SELECT * FROM readings", []
        if device_id:
            sql, args = sql + " WHERE device_id=?", [device_id]
        async with self.db.execute(sql + " ORDER BY ts DESC, id DESC LIMIT ?", (*args, limit)) as cur:
            return [Reading(**dict(r)) async for r in cur]

    async def security_events(self, limit: int = 100) -> list[SecurityEvent]:
        async with self.db.execute(
                "SELECT * FROM security_events ORDER BY ts DESC, rowid DESC LIMIT ?", (limit,)) as cur:
            return [SecurityEvent(**dict(r)) async for r in cur]

    async def alerts(self, limit: int = 100) -> list[Alert]:
        async with self.db.execute("SELECT * FROM alerts ORDER BY ts DESC LIMIT ?", (limit,)) as cur:
            return [Alert(**{**dict(r), "resolved": bool(r["resolved"])}) async for r in cur]

    # --- komutlar ----------------------------------------------------------------------
    async def add_command(self, device_id: str, command: str, value: int,
                          cmd_id: int | None = None, now: int | None = None) -> Command:
        now = int(time.time()) if now is None else now
        cur = await self.db.execute(
            "INSERT INTO commands (id, device_id, command, value, status, created_ts, updated_ts) "
            "VALUES (?, ?, ?, ?, 'pending', ?, ?)",
            (cmd_id, device_id, command, value, now, now),
        )
        await self.db.commit()
        return await self.command(cur.lastrowid)

    async def command(self, cmd_id: int) -> Command | None:
        async with self.db.execute("SELECT * FROM commands WHERE id=?", (cmd_id,)) as cur:
            row = await cur.fetchone()
        return Command(**dict(row)) if row else None

    async def commands(self, device_id: str | None = None, limit: int = 50) -> list[Command]:
        sql, args = "SELECT * FROM commands", []
        if device_id:
            sql, args = sql + " WHERE device_id=?", [device_id]
        async with self.db.execute(sql + " ORDER BY id DESC LIMIT ?", (*args, limit)) as cur:
            return [Command(**dict(r)) async for r in cur]

    async def first_pending(self, device_id: str) -> Command | None:
        async with self.db.execute(
                "SELECT * FROM commands WHERE device_id=? AND status='pending' ORDER BY id LIMIT 1",
                (device_id,)) as cur:
            row = await cur.fetchone()
        return Command(**dict(row)) if row else None

    async def update_command(self, cmd_id: int, status: str, detail: str | None = None,
                             now: int | None = None) -> None:
        now = int(time.time()) if now is None else now
        await self.db.execute("UPDATE commands SET status=?, detail=?, updated_ts=? WHERE id=?",
                              (status, detail, now, cmd_id))
        await self.db.commit()

    async def stale_sent(self, older_than: int) -> list[Command]:
        """`older_than` zamanından önce gönderilmiş ve hâlâ ACK bekleyen komutlar."""
        async with self.db.execute(
                "SELECT * FROM commands WHERE status='sent' AND updated_ts < ? ORDER BY id",
                (older_than,)) as cur:
            return [Command(**dict(r)) async for r in cur]
