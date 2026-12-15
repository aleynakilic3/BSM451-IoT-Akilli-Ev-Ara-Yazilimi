"""Edge'in kullandığı uç noktalar (#8, rol `edge`). CONTRACTS.md bölüm 12.

| Yöntem ve yol                | Ne yapar                                                       |
|------------------------------|----------------------------------------------------------------|
| POST /ingest/batch           | edge'in biriktirdiği ölçüm/alarm/olay/cihaz durumunu toplu alır |
| GET  /commands/pending       | panelin verdiği, henüz edge'e ulaşmamış komutlar               |
| POST /commands/{id}/status   | edge komutun durumunu bildirir (sent / acked / failed)         |

Tekrar gönderime dayanıklı (idempotent): edge aynı paketi iki kez gönderse de (ör. yanıt yolda
kaybolduysa) aynı id'li kayıt ikinci kez yazılmaz, `duplicates` olarak sayılır.
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from cloud.api.auth import edge_only
from cloud.api.db.database import get_db
from cloud.api.db.tables import (AggregateRow, AlertRow, CommandRow, DeviceRow, ReadingRow,
                                 SecurityEventRow)
from common.models import Command, CommandStatusUpdate, IngestBatch, IngestResult, reading_hash

router = APIRouter(tags=["edge"])

# Komut durumu yalnızca ileri gider: pending(0) -> sent(1) -> acked/failed(2).
# Geç gelen eski bir bildirim (ör. "sent", "acked"dan sonra) durumu geri almaz.
STEP = {"pending": 0, "sent": 1, "acked": 2, "failed": 2}


def _insert_new(db: Session, table, items: list) -> tuple[int, int]:
    """id'si tabloda olmayanları ekler. (eklenen, zaten_var) döndürür."""
    if not items:
        return 0, 0
    ids = [i.id for i in items]
    existing = set(db.scalars(select(table.id).where(table.id.in_(ids))))
    new = 0
    for item in items:
        if item.id in existing:
            continue
        existing.add(item.id)          # aynı partide iki kez gelirse de bir kez yaz
        db.add(table(**item.model_dump()))
        new += 1
    return new, len(items) - new


@router.post("/ingest/batch", response_model=IngestResult)
def ingest_batch(batch: IngestBatch, claims: dict = Depends(edge_only), db: Session = Depends(get_db)):
    """Edge -> bulut toplu aktarım. Her UPLINK_INTERVAL_SEC (10 sn) bir çağrılır."""
    if batch.edge_id != claims["sub"]:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "edge_id token'daki kimlikle aynı değil")

    readings = [r if r.hash else r.model_copy(update={"hash": reading_hash(r)}) for r in batch.readings]
    accepted = duplicates = 0
    for table, items in [(ReadingRow, readings), (AlertRow, batch.alerts),
                         (SecurityEventRow, batch.security_events)]:
        a, d = _insert_new(db, table, items)
        accepted, duplicates = accepted + a, duplicates + d

    # Dakika özeti aynı anahtarla tekrar gelirse son hali yazılır (merge = varsa güncelle, yoksa ekle).
    for agg in batch.aggregates:
        db.merge(AggregateRow(**agg.model_dump()))
        accepted += 1

    # Cihaz durumu: edge'in bildirdiği son hal. Alarm çözme gibi bulut tarafı alanlara dokunulmaz.
    for dev in batch.devices:
        row = db.get(DeviceRow, dev.id)
        if row is not None:
            row.status, row.last_seen = dev.status, dev.last_seen

    db.commit()
    return IngestResult(accepted=accepted, duplicates=duplicates)


@router.get("/commands/pending", response_model=list[Command], dependencies=[Depends(edge_only)])
def pending_commands(db: Session = Depends(get_db)):
    rows = db.scalars(select(CommandRow).where(CommandRow.status == "pending").order_by(CommandRow.id))
    return [Command.model_validate(r, from_attributes=True) for r in rows]


@router.post("/commands/{command_id}/status", response_model=Command, dependencies=[Depends(edge_only)])
def update_command_status(command_id: int, body: CommandStatusUpdate, db: Session = Depends(get_db)):
    row = db.get(CommandRow, command_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "komut bulunamadı")
    if STEP[body.status] > STEP[row.status]:
        row.status, row.detail, row.updated_ts = body.status, body.detail, int(time.time())
        db.commit()
    return Command.model_validate(row, from_attributes=True)
