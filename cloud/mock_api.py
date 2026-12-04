"""Mock bulut API'si: gerçek API (#8) hazır olana kadar panel (#9) buna bağlanır.

Uç noktalar, istek/yanıt biçimleri ve JWT girişi CONTRACTS.md'deki gerçek API ile
aynıdır; yalnızca veri sahtedir ve bellekte tutulur (yeniden başlatınca sıfırlanır).

Çalıştırma (repo kökünden):
    uvicorn cloud.mock_api:app --reload --port 8000
    Tarayıcı: http://localhost:8000/docs  (Swagger, tüm uç noktalar denenebilir)
Giriş: kullanıcı/parola .env'deki PANEL_USER / PANEL_PASSWORD, yoksa admin / admin.

Sahte veri: her 10 sn'lik "tik" için cihaz başına ölçüm üretilir (son 2 saat hazır gelir).
- Her saatin 50-52. dakikalarında salon sıcaklığı 30 °C'yi geçer -> temp_high alarmı
- Her saatin 20. dakikasında nabız 120'yi geçer -> hr_high uyarısı
- Her saatin 40-44. dakikalarında bileklik (hr01) offline olur
- Komutlar 1 sn sonra "sent", 3 sn sonra "acked" olur ve cihazın durumunu değiştirir
"""
from __future__ import annotations

import math
import os
import random
import time
import uuid

import jwt
from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from common.devices import DEVICES, METRICS
from common.models import (Aggregate, Alert, Command, CommandCreate, Device, LoginRequest,
                           Reading, SecurityEvent, TokenResponse, VerifyResult, reading_hash)

TICK = 10                   # saniye
HISTORY = 2 * 3600          # açılışta üretilen geçmiş
KEEP = 3 * 3600             # bundan eski ölçümler silinir
JWT_SECRET = os.getenv("JWT_SECRET") or "mock-gizli-anahtar-degistir-32bayt!"
JWT_TTL = int(os.getenv("JWT_TTL_MIN") or 15) * 60
USER = os.getenv("PANEL_USER") or "admin"
PASSWORD = os.getenv("PANEL_PASSWORD") or "admin"

app = FastAPI(title="IoT Akıllı Ev - MOCK API", version="mock")
bearer = HTTPBearer(auto_error=False)

# --- Bellekteki durum -----------------------------------------------------------
readings: list[Reading] = []
alerts: list[Alert] = []
commands: list[Command] = []
events: list[SecurityEvent] = []
last_seen: dict[str, int] = {}
state = {"lb01": {"on": 1, "b": 70}, "pl01": {"on": 1}, "mo01": {"enable": 1},
         "th01": {"period": 5}, "flags": set(), "last": {}, "tick": 0}


def _add(dev: str, ts: int, key: str, value: float) -> None:
    """Ölçümü ekler; ardışık aynı değerleri atar (deadband'in basit hâli)."""
    if state["last"].get((dev, key)) == value:
        return
    state["last"][(dev, key)] = value
    m = METRICS[key]
    r = Reading(id=f"{dev}:{ts * 1000}:{m.name}", device_id=dev, ts=ts, metric=m.name, value=value)
    r.hash = reading_hash(r)
    readings.append(r)


def _alert(dev: str, ts: int, rule: str, level: str, active: bool, msg: str) -> None:
    """Koşul yeni doğru olduysa bir kez alarm üretir (kenar tetiklemeli)."""
    if active and rule not in state["flags"]:
        alerts.append(Alert(id=uuid.uuid4().hex, device_id=dev, ts=ts, rule=rule,
                            level=level, message=msg))
    if active:
        state["flags"].add(rule)
    else:
        state["flags"].discard(rule)


def _tick(ts: int) -> None:
    rnd = random.Random(ts)                 # aynı tik hep aynı veriyi üretir
    minute = ts // 60 % 60
    day = 2 * math.pi * (ts % 86400 - 6 * 3600) / 86400   # en sıcak an 15:00 TR
    for dev in ("th01", "lb01", "pl01", "dr01", "mo01"):
        last_seen[dev] = ts

    t = round(22 + 3 * math.sin(day) + rnd.uniform(-0.2, 0.2) + (9 if 50 <= minute <= 52 else 0), 1)
    _add("th01", ts, "t", t)
    _add("th01", ts, "h", float(round(45 + 5 * math.cos(day) + rnd.uniform(-1, 1))))
    _alert("th01", ts, "temp_high", "critical", t > 30, f"Salon sıcaklığı {t} °C (> 30)")

    _add("lb01", ts, "on", float(state["lb01"]["on"]))
    _add("lb01", ts, "b", float(state["lb01"]["b"]))
    on = state["pl01"]["on"]
    _add("pl01", ts, "on", float(on))
    _add("pl01", ts, "p", round(rnd.uniform(60, 120), 1) if on else 0.0)
    if state["mo01"]["enable"]:
        _add("mo01", ts, "m", float(rnd.random() < 0.15))
    _add("dr01", ts, "o", float(rnd.random() < 0.1))
    _add("dr01", ts, "bat", float(87 - ts // 3600 % 5))

    online = not 40 <= minute <= 44
    if online:
        last_seen["hr01"] = ts
        bpm = float(round(72 + 6 * math.sin(ts / 300) + rnd.uniform(-3, 3) + (55 if minute == 20 else 0)))
        _add("hr01", ts, "bpm", bpm)
        _alert("hr01", ts, "hr_high", "warning", bpm > 120, f"Nabız {bpm:.0f} bpm (> 120)")
    _alert("hr01", ts, "offline", "info", not online, "Nabız bilekliği bağlantısı koptu")


def _advance() -> int:
    """Son tikten şimdiye kadar eksik veriyi üretir, komutları ilerletir."""
    now = int(time.time())
    if not state["tick"]:
        state["tick"] = (now - HISTORY) // TICK * TICK
        events.extend([
            SecurityEvent(id=uuid.uuid4().hex, ts=now - 1800, device_id="th01", kind="replay",
                          protocol="mqtt", detail="sayaç <= son sayaç"),
            SecurityEvent(id=uuid.uuid4().hex, ts=now - 1200, device_id="pl01", kind="bad_tag",
                          protocol="http", detail="tag doğrulanamadı"),
            SecurityEvent(id=uuid.uuid4().hex, ts=now - 600, device_id="zz99", kind="unknown_device",
                          protocol="mqtt", detail="kayıtlı olmayan cihaz"),
        ])
    while state["tick"] + TICK <= now:
        state["tick"] += TICK
        _tick(state["tick"])
    while readings and readings[0].ts < now - KEEP:
        readings.pop(0)

    for c in commands:
        age = now - c.created_ts
        if c.status == "pending" and age >= 1:
            c.status, c.updated_ts = "sent", now
        if c.status == "sent" and age >= 3:
            c.status, c.updated_ts = "acked", now
            state.setdefault(c.device_id, {})[c.command] = c.value
            if c.device_id in ("lb01", "pl01"):    # yeni durum hemen görünsün
                key = {"power": "on", "brightness": "b"}[c.command]
                _add(c.device_id, now, key, float(c.value))
    return now


def panel_user(cred: HTTPAuthorizationCredentials | None = Depends(bearer)) -> dict:
    """Authorization: Bearer <token> başlığını doğrular, yoksa 401."""
    if cred is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "token yok")
    try:
        claims = jwt.decode(cred.credentials, JWT_SECRET, algorithms=["HS256"])
    except jwt.PyJWTError as e:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, f"geçersiz token: {e}") from None
    _advance()
    return claims


# --- Uç noktalar ------------------------------------------------------------------
@app.get("/health")
def health():
    return {"status": "ok", "mock": True}


@app.post("/auth/token", response_model=TokenResponse)
def login(body: LoginRequest):
    if (body.username, body.password) != (USER, PASSWORD):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "kullanıcı adı ya da parola yanlış")
    now = int(time.time())
    token = jwt.encode({"sub": body.username, "role": "panel", "iat": now, "exp": now + JWT_TTL},
                       JWT_SECRET, algorithm="HS256")
    return TokenResponse(access_token=token, expires_in=JWT_TTL)


@app.get("/devices", response_model=list[Device], dependencies=[Depends(panel_user)])
def list_devices():
    now = int(time.time())
    return [Device(id=d.id, name=d.name, room=d.room, protocol=d.protocol,
                   status="online" if now - last_seen.get(d.id, 0) <= 60 else "offline",
                   last_seen=last_seen.get(d.id), commands=[c.name for c in d.commands])
            for d in DEVICES.values()]


@app.get("/readings", response_model=list[Reading], dependencies=[Depends(panel_user)])
def list_readings(device_id: str | None = None, metric: str | None = None,
                  since: int | None = None, until: int | None = None, limit: int = 1000):
    since = since if since is not None else int(time.time()) - 3600
    rows = [r for r in readings if r.ts >= since and (until is None or r.ts <= until)
            and (device_id is None or r.device_id == device_id)
            and (metric is None or r.metric == metric)]
    return rows[-limit:]


@app.get("/readings/latest", response_model=list[Reading], dependencies=[Depends(panel_user)])
def latest_readings():
    latest: dict[tuple[str, str], Reading] = {}
    for r in readings:
        latest[(r.device_id, r.metric)] = r
    return list(latest.values())


@app.get("/readings/{reading_id}/verify", response_model=VerifyResult,
         dependencies=[Depends(panel_user)])
def verify_reading(reading_id: str):
    for r in readings:
        if r.id == reading_id:
            computed = reading_hash(r)
            return VerifyResult(id=r.id, stored_hash=r.hash, computed_hash=computed,
                                ok=computed == r.hash)
    raise HTTPException(status.HTTP_404_NOT_FOUND, "ölçüm bulunamadı")


@app.get("/aggregates", response_model=list[Aggregate], dependencies=[Depends(panel_user)])
def list_aggregates(device_id: str | None = None, metric: str | None = None,
                    since: int | None = None):
    now = int(time.time())
    since = since if since is not None else now - 3600
    groups: dict[tuple[str, int, str], list[float]] = {}
    for r in readings:
        minute = r.ts // 60 * 60
        if (r.ts >= since and minute < now // 60 * 60
                and (device_id is None or r.device_id == device_id)
                and (metric is None or r.metric == metric)):
            groups.setdefault((r.device_id, minute, r.metric), []).append(r.value)
    return [Aggregate(device_id=d, minute=m, metric=k, avg=round(sum(v) / len(v), 2),
                      min=min(v), max=max(v), count=len(v))
            for (d, m, k), v in sorted(groups.items(), key=lambda x: x[0][1])]


@app.get("/alerts", response_model=list[Alert], dependencies=[Depends(panel_user)])
def list_alerts(resolved: bool | None = None, device_id: str | None = None, limit: int = 100):
    rows = [a for a in alerts if (resolved is None or a.resolved == resolved)
            and (device_id is None or a.device_id == device_id)]
    return sorted(rows, key=lambda a: a.ts, reverse=True)[:limit]


@app.post("/alerts/{alert_id}/resolve", response_model=Alert, dependencies=[Depends(panel_user)])
def resolve_alert(alert_id: str):
    for a in alerts:
        if a.id == alert_id:
            a.resolved = True
            return a
    raise HTTPException(status.HTTP_404_NOT_FOUND, "alarm bulunamadı")


@app.get("/commands", response_model=list[Command], dependencies=[Depends(panel_user)])
def list_commands(device_id: str | None = None, limit: int = 50):
    rows = [c for c in commands if device_id is None or c.device_id == device_id]
    return sorted(rows, key=lambda c: c.id, reverse=True)[:limit]


@app.post("/commands", response_model=Command, status_code=status.HTTP_201_CREATED,
          dependencies=[Depends(panel_user)])
def create_command(body: CommandCreate):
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
    now = int(time.time())
    cmd = Command(id=len(commands) + 1, device_id=dev.id, command=spec.name, value=body.value,
                  created_ts=now, updated_ts=now)
    commands.append(cmd)
    return cmd


@app.get("/security-events", response_model=list[SecurityEvent],
         dependencies=[Depends(panel_user)])
def list_security_events(limit: int = 100):
    return sorted(events, key=lambda e: e.ts, reverse=True)[:limit]
