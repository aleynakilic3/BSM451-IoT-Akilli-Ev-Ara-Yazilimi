"""Ortak veri şeması: edge, bulut API'si, mock API ve panel aynı modelleri kullanır.

Tüm zamanlar Unix zamanı, saniye, UTC (int). Panel gösterirken Türkiye saatine çevirir.
Alan adları CONTRACTS.md'deki tablolarla birebir aynıdır.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Protocol = Literal["mqtt", "http", "ble"]
DeviceStatus = Literal["online", "offline", "unknown"]
AlertLevel = Literal["info", "warning", "critical"]
CommandStatus = Literal["pending", "sent", "acked", "failed"]
SecurityKind = Literal["replay", "bad_tag", "unknown_device", "bad_format"]
ReadingFlag = Literal["out_of_range", "anomaly"]
# edge.core.ingest() sonucu; adaptörler bunu protokolün hata koduna çevirir
IngestStatus = Literal["ok", "bad_format", "unknown_device", "bad_tag", "replay"]


class Device(BaseModel):
    id: str
    name: str
    room: str
    protocol: Protocol
    status: DeviceStatus = "unknown"
    last_seen: int | None = None
    commands: list[str] = []


class Reading(BaseModel):
    id: str                       # "<cihaz_id>:<sayaç>:<metrik>" -> tekrar gönderimde aynı kalır
    device_id: str
    ts: int
    metric: str                   # common.devices.METRICS[...].name, ör. "temperature"
    value: float
    flag: ReadingFlag | None = None
    hash: str = ""                # Ascon-Hash256 (hex); edge kaydederken doldurur


class Aggregate(BaseModel):
    device_id: str
    minute: int                   # dakikanın başlangıcı (ts // 60 * 60)
    metric: str
    avg: float
    min: float
    max: float
    count: int


class Alert(BaseModel):
    id: str                       # uuid4().hex
    device_id: str
    ts: int
    rule: str                     # "temp_high" | "night_intrusion" | "hr_high" | "anomaly" | "offline"
    level: AlertLevel
    message: str
    resolved: bool = False


class Command(BaseModel):
    id: int
    device_id: str
    command: str                  # common.devices CommandSpec.name, ör. "power"
    value: int
    status: CommandStatus = "pending"
    created_ts: int
    updated_ts: int
    detail: str | None = None     # "failed" ise neden


class SecurityEvent(BaseModel):
    id: str
    ts: int
    device_id: str | None         # bilinmeyen cihazda zarftaki kimlik, okunamazsa None
    kind: SecurityKind
    protocol: Protocol
    detail: str = ""


class ProcessOutput(BaseModel):
    """edge/processing Processor.process() ve flush() çıktısı (#7)."""
    readings: list[Reading] = []
    aggregates: list[Aggregate] = []
    alerts: list[Alert] = []


# --- İstek gövdeleri ----------------------------------------------------------

class LoginRequest(BaseModel):
    username: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int               # saniye


class CommandCreate(BaseModel):
    device_id: str
    command: str
    value: int


class CommandStatusUpdate(BaseModel):
    status: Literal["sent", "acked", "failed"]
    detail: str | None = None


class IngestBatch(BaseModel):
    """Edge -> bulut toplu gönderim (her 10 sn). Kayıtlar id ile tekilleşir."""
    edge_id: str
    readings: list[Reading] = []
    aggregates: list[Aggregate] = []
    alerts: list[Alert] = []
    security_events: list[SecurityEvent] = []
    devices: list[Device] = Field(default_factory=list)   # durum / son görülme


class IngestResult(BaseModel):
    accepted: int
    duplicates: int


class VerifyResult(BaseModel):
    id: str
    stored_hash: str
    computed_hash: str
    ok: bool


def reading_hash(r: Reading) -> str:
    """Ascon-Hash256("<id>|<device_id>|<ts>|<metric>|<value>") hex. Edge ve bulut aynı fonksiyonu kullanır."""
    from common.crypto.ascon import ascon_hash
    text = f"{r.id}|{r.device_id}|{r.ts}|{r.metric}|{r.value!r}"
    return ascon_hash(text.encode("utf-8")).hex()
