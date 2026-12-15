"""Outbox (#8): buluta gidecek veriyi önce edge'in kendi SQLite'ına yazan kuyruk.

Neden? İnternet ya da Render bir süre kapalı olabilir. Veri doğrudan gönderilip yolda
kaybolmasın diye iki adım var:

    1. collect(): yeni ölçüm/alarm/olay/özet + cihaz durumu -> bir IngestBatch -> outbox tablosuna
       (sent = 0). Hangi satıra kadar alındığı `uplink_state` tablosunda tutulur (rowid).
    2. flush() (service.py): outbox'taki gönderilmemiş partiler sırayla POST /ingest/batch ile
       gönderilir. Başarılıysa sent = 1, bulut yoksa attempts + 1 ve sonra tekrar denenir.

Edge yeniden başlasa bile hiçbir şey kaybolmaz ya da iki kez gitmez: kuyruk ve "nereye kadar
alındı" bilgisi dosyada. Bulut tarafı da aynı id'yi ikinci kez yazmaz (idempotent).

outbox.sent: 0 = bekliyor, 1 = gönderildi, -1 = bulut reddetti (4xx, tekrar denenmez).
"""
from __future__ import annotations

from common.models import Aggregate, Alert, IngestBatch, Reading, SecurityEvent
from edge.storage.db import EdgeDB

BATCH_LIMIT = 500        # bir partide tablo başına en fazla bu kadar satır
KEEP_SENT = 1000         # gönderilmiş partilerden yalnızca son bu kadarı saklanır

# tablo adı -> (IngestBatch alanı, model)
TABLES = {
    "readings": ("readings", Reading),
    "aggregates": ("aggregates", Aggregate),
    "alerts": ("alerts", Alert),
    "security_events": ("security_events", SecurityEvent),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS uplink_state (      -- her tablodan hangi satıra kadar outbox'a alındı
    tablo      TEXT PRIMARY KEY,
    last_rowid INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS uplink_commands (   -- buluttan gelen komutlar ve buluta son bildirilen durum
    id       INTEGER PRIMARY KEY,
    reported TEXT NOT NULL
);
"""


class Outbox:
    def __init__(self, db: EdgeDB, edge_id: str) -> None:
        self.db = db
        self.edge_id = edge_id
        self._last_devices: list[dict] | None = None   # en son gönderilen cihaz durumları

    async def setup(self) -> None:
        await self.db.db.executescript(SCHEMA)
        await self.db.commit()

    # --- 1. topla ---------------------------------------------------------------------------
    async def _last_rowid(self, table: str) -> int:
        async with self.db.db.execute(
                "SELECT last_rowid FROM uplink_state WHERE tablo=?", (table,)) as cur:
            row = await cur.fetchone()
        return row[0] if row else 0

    async def _new_rows(self, table: str, model) -> tuple[list, int | None]:
        """Son alınandan sonraki satırlar (model listesi) ve en büyük rowid."""
        after = await self._last_rowid(table)
        async with self.db.db.execute(
                f"SELECT rowid AS _rowid, * FROM {table} WHERE rowid > ? ORDER BY rowid LIMIT ?",
                (after, BATCH_LIMIT)) as cur:
            rows = [dict(r) async for r in cur]
        if not rows:
            return [], None
        last = rows[-1]["_rowid"]
        items = []
        for r in rows:
            r.pop("_rowid")
            if "resolved" in r:
                r["resolved"] = bool(r["resolved"])     # SQLite 0/1 -> true/false
            items.append(model(**r))
        return items, last

    async def collect(self) -> int:
        """Yeni veriyi parti parti outbox'a yazar. Kaç parti oluştuğunu döndürür."""
        made = 0
        while True:
            fields: dict[str, list] = {}
            marks: dict[str, int] = {}
            full = False
            for table, (field, model) in TABLES.items():
                items, last = await self._new_rows(table, model)
                fields[field] = items
                if last is not None:
                    marks[table] = last
                full = full or len(items) == BATCH_LIMIT

            devices = await self.db.devices()
            snapshot = [d.model_dump() for d in devices]
            devices_changed = snapshot != self._last_devices
            if not marks and not devices_changed:
                return made

            batch = IngestBatch(edge_id=self.edge_id, devices=devices if devices_changed else [], **fields)
            await self.db.db.execute("INSERT INTO outbox (payload) VALUES (?)", (batch.model_dump_json(),))
            for table, last in marks.items():
                await self.db.db.execute(
                    "INSERT INTO uplink_state (tablo, last_rowid) VALUES (?, ?) "
                    "ON CONFLICT(tablo) DO UPDATE SET last_rowid=excluded.last_rowid", (table, last))
            await self.db.commit()          # parti ve "nereye kadar" bilgisi birlikte kaydedilir
            self._last_devices = snapshot
            made += 1
            if not full:
                return made

    # --- 2. gönderilecekler ---------------------------------------------------------------------
    async def waiting(self, limit: int = 20) -> list[tuple[int, str]]:
        """Gönderilmemiş partiler, eskiden yeniye: [(id, json), ...]."""
        async with self.db.db.execute(
                "SELECT id, payload FROM outbox WHERE sent=0 ORDER BY id LIMIT ?", (limit,)) as cur:
            return [(r["id"], r["payload"]) async for r in cur]

    async def count_waiting(self) -> int:
        async with self.db.db.execute("SELECT COUNT(*) FROM outbox WHERE sent=0") as cur:
            return (await cur.fetchone())[0]

    async def mark(self, outbox_id: int, sent: int) -> None:
        """sent: 1 gönderildi, -1 reddedildi, 0 (yalnızca deneme sayısı artar)."""
        await self.db.db.execute("UPDATE outbox SET sent=?, attempts=attempts+1 WHERE id=?",
                                 (sent, outbox_id))
        await self.db.commit()

    async def cleanup(self) -> None:
        """Eski gönderilmiş partileri siler (dosya sonsuza kadar büyümesin)."""
        await self.db.db.execute(
            "DELETE FROM outbox WHERE sent=1 AND id NOT IN "
            "(SELECT id FROM outbox WHERE sent=1 ORDER BY id DESC LIMIT ?)", (KEEP_SENT,))
        await self.db.commit()
