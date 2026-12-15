"""Bulut veritabanı tabloları (#8). SQLAlchemy ORM.

Alanlar CONTRACTS.md bölüm 11 ve common/models.py ile birebir aynıdır; böylece bir satır
`Reading.model_validate(satir)` ile doğrudan API'nin JSON modeline çevrilir.
Aynı tablolar Supabase'te (PostgreSQL) ve testlerde (SQLite) çalışır.
"""
from __future__ import annotations

from sqlalchemy import JSON, BigInteger, Boolean, Float, Index, Integer, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class DeviceRow(Base):
    __tablename__ = "devices"
    id: Mapped[str] = mapped_column(String(4), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    room: Mapped[str] = mapped_column(String(50))
    protocol: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(10), default="unknown")
    last_seen: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    commands: Mapped[list] = mapped_column(JSON, default=list)


class ReadingRow(Base):
    __tablename__ = "readings"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)    # "<cihaz>:<sayaç>:<metrik>"
    device_id: Mapped[str] = mapped_column(String(4))
    ts: Mapped[int] = mapped_column(BigInteger)
    metric: Mapped[str] = mapped_column(String(30))
    value: Mapped[float] = mapped_column(Float)
    flag: Mapped[str | None] = mapped_column(String(20), nullable=True)
    hash: Mapped[str] = mapped_column(String(64), default="")

    __table_args__ = (Index("ix_readings_dev_metric_ts", "device_id", "metric", "ts"),
                      Index("ix_readings_ts", "ts"))


class AggregateRow(Base):
    __tablename__ = "aggregates"
    device_id: Mapped[str] = mapped_column(String(4), primary_key=True)
    minute: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    metric: Mapped[str] = mapped_column(String(30), primary_key=True)
    avg: Mapped[float] = mapped_column(Float)
    min: Mapped[float] = mapped_column(Float)
    max: Mapped[float] = mapped_column(Float)
    count: Mapped[int] = mapped_column(Integer)


class AlertRow(Base):
    __tablename__ = "alerts"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    device_id: Mapped[str] = mapped_column(String(4))
    ts: Mapped[int] = mapped_column(BigInteger, index=True)
    rule: Mapped[str] = mapped_column(String(30))
    level: Mapped[str] = mapped_column(String(10))
    message: Mapped[str] = mapped_column(Text)
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)


class CommandRow(Base):
    __tablename__ = "commands"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)  # bulut verir
    device_id: Mapped[str] = mapped_column(String(4))
    command: Mapped[str] = mapped_column(String(30))
    value: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(10), default="pending", index=True)
    created_ts: Mapped[int] = mapped_column(BigInteger)
    updated_ts: Mapped[int] = mapped_column(BigInteger)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)


class SecurityEventRow(Base):
    __tablename__ = "security_events"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    ts: Mapped[int] = mapped_column(BigInteger, index=True)
    device_id: Mapped[str | None] = mapped_column(String(10), nullable=True)
    kind: Mapped[str] = mapped_column(String(20))
    protocol: Mapped[str] = mapped_column(String(10))
    detail: Mapped[str] = mapped_column(Text, default="")
