"""Veritabanı bağlantısı (#8): Supabase PostgreSQL ya da yerelde SQLite.

    engine = make_engine("postgresql://...")     # Supabase > Connect > Session pooler
    create_tables(engine)                        # tablolar yoksa oluşturur, cihaz defterini yazar
    with Session(engine) as s: ...

Uç noktalar oturumu `s: Session = Depends(get_db)` ile alır; her istek kendi oturumunu açar, kapatır.

Supabase'in verdiği adres `postgresql://...` ile başlar; SQLAlchemy'nin psycopg 3 sürücüsünü
kullanması için başı `postgresql+psycopg://` yapılır (elle düzeltmeye gerek yok).
"""
from __future__ import annotations

from collections.abc import Iterator

from fastapi import Request
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session

from cloud.api.db.tables import Base, DeviceRow
from common.devices import DEVICES


def normalize_url(url: str) -> str:
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


def make_engine(url: str) -> Engine:
    url = normalize_url(url)
    if url.startswith("sqlite"):
        # FastAPI istekleri farklı iş parçacıklarında çalışır; SQLite'a buna izin ver.
        engine = create_engine(url, connect_args={"check_same_thread": False})

        @event.listens_for(engine, "connect")
        def _wal(conn, _record):          # okuma ve yazma aynı anda olabilsin
            if ":memory:" not in url:
                conn.execute("PRAGMA journal_mode=WAL")
        return engine
    # pool_pre_ping: Supabase boşta kalan bağlantıyı kapatırsa istek hata vermesin, yenisi açılsın.
    return create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5)


def create_tables(engine: Engine) -> None:
    """Eksik tabloları oluşturur, common.devices.DEVICES'taki cihazları ekler (durumlarına dokunmaz)."""
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        for d in DEVICES.values():
            row = s.get(DeviceRow, d.id)
            if row is None:
                row = DeviceRow(id=d.id, status="unknown", last_seen=None)
                s.add(row)
            row.name, row.room, row.protocol = d.name, d.room, d.protocol
            row.commands = [c.name for c in d.commands]
        s.commit()


def get_db(request: Request) -> Iterator[Session]:
    """FastAPI bağımlılığı: istek başına bir veritabanı oturumu."""
    with Session(request.app.state.engine) as s:
        yield s
