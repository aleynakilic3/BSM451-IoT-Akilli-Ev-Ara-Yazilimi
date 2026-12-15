"""Panelin kullandığı uç noktalar (#8, rol `panel`). CONTRACTS.md bölüm 12.

Mock API (cloud/mock_api.py) ile aynı yollar, parametreler ve JSON; panel yalnızca
API_BASE_URL'i değiştirerek mock'tan buraya geçer. Fark: veri sahte değil, Supabase'ten gelir.

REST mantığı: her yol bir kaynaktır (devices, readings, alerts, commands ...).
GET okur, POST yeni kayıt oluşturur ya da bir işlem yapar (alarmı çöz).
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from cloud.api.auth import panel_only
from cloud.api.config import DEVICE_TIMEOUT_SEC
from cloud.api.db.database import get_db
from cloud.api.db.tables import (AggregateRow, AlertRow, CommandRow, DeviceRow, ReadingRow,
                                 SecurityEventRow)
from common.devices import DEVICES
from common.models import (Aggregate, Alert, Command, CommandCreate, Device, Reading,
                           SecurityEvent, VerifyResult, reading_hash)

# Bu dosyadaki her uç nokta geçerli bir `panel` token'ı ister (yoksa 401, edge token'ıysa 403).
router = APIRouter(dependencies=[Depends(panel_only)], tags=["panel"])


def _now() -> int:
    return int(time.time())


# --- cihazlar ------------------------------------------------------------------------
@router.get("/devices", response_model=list[Device])
def list_devices(db: Session = Depends(get_db)):
    """Cihazlar ve durumları. Durumu edge bildirir; uzun süre ses gelmezse 'offline' sayılır."""
    now = _now()
    out = []
    order = list(DEVICES)                     # mock'taki sıra: th01, mo01, lb01, pl01, dr01, hr01
    rows = sorted(db.scalars(select(DeviceRow)), key=lambda r: order.index(r.id) if r.id in order else 99)
    for row in rows:
        d = Device.model_validate(row, from_attributes=True)
        if d.status == "online" and (d.last_seen is None or now - d.last_seen > DEVICE_TIMEOUT_SEC):
            d.status = "offline"
        out.append(d)
    return out


# --- ölçümler --------------------------------------------------------------------------
@router.get("/readings", response_model=list[Reading])
def list_readings(device_id: str | None = None, metric: str | None = None,
                  since: int | None = None, until: int | None = None, limit: int = 1000,
                  db: Session = Depends(get_db)):
    """Ölçümler eskiden yeniye. Aralıkta limit'ten fazla varsa en yeni `limit` tanesi."""
    since = since if since is not None else _now() - 3600
    q = select(ReadingRow).where(ReadingRow.ts >= since)
    if until is not None:
        q = q.where(ReadingRow.ts <= until)
    if device_id:
        q = q.where(ReadingRow.device_id == device_id)
    if metric:
        q = q.where(ReadingRow.metric == metric)
    # En yeni `limit` tanesini al (yeniden eskiye), sonra listeyi ters çevir (eskiden yeniye).
    rows = db.scalars(q.order_by(ReadingRow.ts.desc(), ReadingRow.id.desc()).limit(limit)).all()
    return [Reading.model_validate(r, from_attributes=True) for r in reversed(rows)]


@router.get("/readings/latest", response_model=list[Reading])
def latest_readings(db: Session = Depends(get_db)):
    """Her (cihaz, metrik) için en son ölçüm."""
    # 1) her (cihaz, metrik) için en büyük ts  2) o ts'li satırları getir
    last = (select(ReadingRow.device_id, ReadingRow.metric, func.max(ReadingRow.ts).label("ts"))
            .group_by(ReadingRow.device_id, ReadingRow.metric).subquery())
    q = select(ReadingRow).join(last, (ReadingRow.device_id == last.c.device_id)
                                & (ReadingRow.metric == last.c.metric) & (ReadingRow.ts == last.c.ts))
    latest: dict[tuple[str, str], Reading] = {}
    for r in db.scalars(q.order_by(ReadingRow.device_id, ReadingRow.metric, ReadingRow.id)):
        latest[(r.device_id, r.metric)] = Reading.model_validate(r, from_attributes=True)
    return list(latest.values())


@router.get("/readings/{reading_id}/verify", response_model=VerifyResult)
def verify_reading(reading_id: str, db: Session = Depends(get_db)):
    """Bütünlük kontrolü: edge'in hesapladığı Ascon-Hash256 ile şimdi hesaplanan aynı mı?"""
    row = db.get(ReadingRow, reading_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "ölçüm bulunamadı")
    r = Reading.model_validate(row, from_attributes=True)
    computed = reading_hash(r)
    return VerifyResult(id=r.id, stored_hash=r.hash, computed_hash=computed, ok=computed == r.hash)


@router.get("/aggregates", response_model=list[Aggregate])
def list_aggregates(device_id: str | None = None, metric: str | None = None,
                    since: int | None = None, db: Session = Depends(get_db)):
    """Dakika özetleri (edge'deki işleme modülü üretir), eskiden yeniye."""
    since = since if since is not None else _now() - 3600
    q = select(AggregateRow).where(AggregateRow.minute >= since // 60 * 60)
    if device_id:
        q = q.where(AggregateRow.device_id == device_id)
    if metric:
        q = q.where(AggregateRow.metric == metric)
    rows = db.scalars(q.order_by(AggregateRow.minute, AggregateRow.device_id, AggregateRow.metric))
    return [Aggregate.model_validate(r, from_attributes=True) for r in rows]


# --- alarmlar ----------------------------------------------------------------------------
@router.get("/alerts", response_model=list[Alert])
def list_alerts(resolved: bool | None = None, device_id: str | None = None, limit: int = 100,
                db: Session = Depends(get_db)):
    """Alarmlar yeniden eskiye."""
    q = select(AlertRow)
    if resolved is not None:
        q = q.where(AlertRow.resolved == resolved)
    if device_id:
        q = q.where(AlertRow.device_id == device_id)
    rows = db.scalars(q.order_by(AlertRow.ts.desc(), AlertRow.id).limit(limit))
    return [Alert.model_validate(r, from_attributes=True) for r in rows]


@router.post("/alerts/{alert_id}/resolve", response_model=Alert)
def resolve_alert(alert_id: str, db: Session = Depends(get_db)):
    row = db.get(AlertRow, alert_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "alarm bulunamadı")
    row.resolved = True
    db.commit()
    return Alert.model_validate(row, from_attributes=True)


# --- komutlar ----------------------------------------------------------------------------
@router.get("/commands", response_model=list[Command])
def list_commands(device_id: str | None = None, limit: int = 50, db: Session = Depends(get_db)):
    """Komutlar yeniden eskiye (durum: pending -> sent -> acked/failed)."""
    q = select(CommandRow)
    if device_id:
        q = q.where(CommandRow.device_id == device_id)
    rows = db.scalars(q.order_by(CommandRow.id.desc()).limit(limit))
    return [Command.model_validate(r, from_attributes=True) for r in rows]


@router.post("/commands", response_model=Command, status_code=status.HTTP_201_CREATED)
def create_command(body: CommandCreate, db: Session = Depends(get_db)):
    """Yeni komut 'pending' olarak kaydedilir; edge 2 sn içinde çekip cihaza gönderir."""
    dev = DEVICES.get(body.device_id)
    if dev is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"bilinmeyen cihaz: {body.device_id}")
    spec = next((c for c in dev.commands if c.name == body.command), None)
    if spec is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            f"{dev.id} bu komutu desteklemiyor: {body.command}")
    if not spec.min <= body.value <= spec.max:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            f"değer {spec.min}..{spec.max} aralığında olmalı")
    now = _now()
    row = CommandRow(device_id=dev.id, command=spec.name, value=body.value, status="pending",
                     created_ts=now, updated_ts=now)
    db.add(row)
    db.commit()            # id'yi veritabanı verir (1, 2, 3 ...)
    return Command.model_validate(row, from_attributes=True)


# --- güvenlik olayları ---------------------------------------------------------------------
@router.get("/security-events", response_model=list[SecurityEvent])
def list_security_events(limit: int = 100, db: Session = Depends(get_db)):
    """Edge'in reddettiği paketler (replay, bad_tag, ...), yeniden eskiye."""
    rows = db.scalars(select(SecurityEventRow)
                      .order_by(SecurityEventRow.ts.desc(), SecurityEventRow.id).limit(limit))
    return [SecurityEvent.model_validate(r, from_attributes=True) for r in rows]
