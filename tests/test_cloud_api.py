"""Bulut API (#8): JWT, roller, panel ve edge uç noktaları. Supabase yerine geçici SQLite dosyası."""
import time

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from cloud import mock_api
from cloud.api.config import DEVICE_TIMEOUT_SEC, Settings
from cloud.api.db.database import normalize_url
from cloud.api.db.tables import ReadingRow
from cloud.api.main import create_app
from common.devices import DEVICES
from common.models import Reading, reading_hash

SECRET = "test-jwt-gizli-anahtar-en-az-32-karakter!"


def ayarlar(tmp_path, **degisen):
    base = dict(database_url=f"sqlite:///{tmp_path / 'cloud.db'}", jwt_secret=SECRET, jwt_ttl_min=15,
                panel_user="admin", panel_password="panel-parola", edge_id="edge-01",
                edge_secret="edge-parola")
    return Settings(**{**base, **degisen})


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(ayarlar(tmp_path))) as c:
        yield c


def giris(client, user, pw):
    r = client.post("/auth/token", json={"username": user, "password": pw})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
def panel(client):
    return giris(client, "admin", "panel-parola")


@pytest.fixture
def edge(client):
    return giris(client, "edge-01", "edge-parola")


def olcum(dev="th01", sayac=1, metric="temperature", value=23.4, ts=None):
    r = Reading(id=f"{dev}:{sayac}:{metric}", device_id=dev, ts=ts or int(time.time()), metric=metric,
                value=value)
    return r.model_copy(update={"hash": reading_hash(r)}).model_dump()


def parti(**alanlar):
    return {"edge_id": "edge-01", **alanlar}


# --- giriş ve yetki ----------------------------------------------------------------------
def test_health_tokensiz(client):
    assert client.get("/health").json() == {"status": "ok"}


def test_token_icerigi(client):
    body = client.post("/auth/token", json={"username": "admin", "password": "panel-parola"}).json()
    assert body["token_type"] == "bearer" and body["expires_in"] == 900
    claims = jwt.decode(body["access_token"], SECRET, algorithms=["HS256"])
    assert claims["sub"] == "admin" and claims["role"] == "panel"
    assert claims["exp"] - claims["iat"] == 900


def test_edge_rolu(client):
    tok = client.post("/auth/token", json={"username": "edge-01", "password": "edge-parola"}).json()
    assert jwt.decode(tok["access_token"], SECRET, algorithms=["HS256"])["role"] == "edge"


@pytest.mark.parametrize("user, pw", [("admin", "yanlis"), ("edge-01", "panel-parola"), ("x", "")])
def test_yanlis_parola_401(client, user, pw):
    assert client.post("/auth/token", json={"username": user, "password": pw}).status_code == 401


def test_tokensiz_bozuk_suresi_dolmus_401(client):
    assert client.get("/devices").status_code == 401
    assert client.get("/devices", headers={"Authorization": "Bearer bozuk"}).status_code == 401
    eski = jwt.encode({"sub": "admin", "role": "panel", "exp": int(time.time()) - 5}, SECRET, "HS256")
    r = client.get("/devices", headers={"Authorization": f"Bearer {eski}"})
    assert r.status_code == 401 and "süresi" in r.json()["detail"]
    sahte = jwt.encode({"sub": "admin", "role": "panel", "exp": int(time.time()) + 60},
                       "baska-anahtar-baska-anahtar-baska-anahtar", "HS256")
    assert client.get("/devices", headers={"Authorization": f"Bearer {sahte}"}).status_code == 401


def test_roller_ayrik_403(client, panel, edge):
    assert client.get("/devices", headers=edge).status_code == 403
    assert client.get("/commands/pending", headers=panel).status_code == 403
    assert client.post("/ingest/batch", headers=panel, json=parti()).status_code == 403


def test_eksik_gizli_bilgi_acilmaz(tmp_path):
    with pytest.raises(RuntimeError, match="PANEL_PASSWORD"):
        with TestClient(create_app(ayarlar(tmp_path, panel_password=""))):
            pass
    with pytest.raises(RuntimeError, match="32"):
        with TestClient(create_app(ayarlar(tmp_path, jwt_secret="kisa"))):
            pass


def test_supabase_adresi_duzeltilir():
    assert normalize_url("postgresql://u:p@h:5432/postgres") == "postgresql+psycopg://u:p@h:5432/postgres"
    assert normalize_url("postgres://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_url("sqlite:///cloud.db") == "sqlite:///cloud.db"


# --- mock ile aynı uç noktalar -----------------------------------------------------------
def test_mock_ile_ayni_uc_noktalar(client):
    def yollar(app):          # Swagger'daki (openapi) tüm yöntem + yol çiftleri
        return {(m.upper(), yol) for yol, ops in app.openapi()["paths"].items() for m in ops}
    gercek = yollar(client.app)
    assert yollar(mock_api.app) <= gercek
    assert {("POST", "/ingest/batch"), ("GET", "/commands/pending"),
            ("POST", "/commands/{command_id}/status")} <= gercek


def test_mock_ile_ayni_parametreler(client):
    """Panelin gönderdiği sorgu parametreleri (device_id, since, limit ...) iki API'de de aynı."""
    def parametreler(app):
        return {(m, yol): sorted(p["name"] for p in op.get("parameters", []))
                for yol, ops in app.openapi()["paths"].items() for m, op in ops.items()}
    gercek = parametreler(client.app)
    for anahtar, adlar in parametreler(mock_api.app).items():
        assert gercek[anahtar] == adlar, anahtar


# --- cihazlar ------------------------------------------------------------------------------
def test_cihazlar_bastan_kayitli(client, panel):
    rows = client.get("/devices", headers=panel).json()
    assert [d["id"] for d in rows] == list(DEVICES)
    lb = next(d for d in rows if d["id"] == "lb01")
    assert lb["status"] == "unknown" and lb["commands"] == ["power", "brightness"]


def test_cihaz_durumu_edgeden_ve_zaman_asimi(client, panel, edge):
    now = int(time.time())
    cihazlar = [{"id": "th01", "name": "x", "room": "salon", "protocol": "mqtt", "status": "online",
                 "last_seen": now},
                {"id": "hr01", "name": "x", "room": "yatak", "protocol": "ble", "status": "online",
                 "last_seen": now - DEVICE_TIMEOUT_SEC - 5}]
    client.post("/ingest/batch", headers=edge, json=parti(devices=cihazlar))
    rows = {d["id"]: d for d in client.get("/devices", headers=panel).json()}
    assert rows["th01"]["status"] == "online" and rows["th01"]["last_seen"] == now
    assert rows["hr01"]["status"] == "offline"          # uzun süredir ses yok
    assert rows["th01"]["name"] == DEVICES["th01"].name  # ad bulutta değişmez


# --- toplu aktarım ve ölçümler -------------------------------------------------------------
def test_parti_ve_tekrar(client, edge, panel):
    p = parti(readings=[olcum(sayac=1), olcum(sayac=2, value=23.6)])
    assert client.post("/ingest/batch", headers=edge, json=p).json() == {"accepted": 2, "duplicates": 0}
    assert client.post("/ingest/batch", headers=edge, json=p).json() == {"accepted": 0, "duplicates": 2}
    ayni_parti = parti(readings=[olcum(sayac=3), olcum(sayac=3)])
    assert client.post("/ingest/batch", headers=edge, json=ayni_parti).json() == {"accepted": 1, "duplicates": 1}
    assert len(client.get("/readings", headers=panel, params={"since": 0}).json()) == 3


def test_baskasi_adina_parti_403(client, edge):
    assert client.post("/ingest/batch", headers=edge, json={"edge_id": "edge-99"}).status_code == 403


def test_olcum_filtre_sira_limit(client, edge, panel):
    now = int(time.time())
    rows = [olcum(sayac=i, ts=now - 100 + i, value=20 + i) for i in range(10)]
    rows.append(olcum(dev="th01", sayac=50, metric="humidity", value=40, ts=now))
    rows.append(olcum(dev="pl01", sayac=1, metric="power", value=80, ts=now))
    client.post("/ingest/batch", headers=edge, json=parti(readings=rows))

    sicak = client.get("/readings", headers=panel, params={"device_id": "th01", "metric": "temperature"}).json()
    assert [r["value"] for r in sicak] == [20 + i for i in range(10)]          # eskiden yeniye
    son3 = client.get("/readings", headers=panel, params={"metric": "temperature", "limit": 3}).json()
    assert [r["value"] for r in son3] == [27, 28, 29]                            # en yeni 3, eskiden yeniye
    aralik = client.get("/readings", headers=panel,
                        params={"metric": "temperature", "since": now - 95, "until": now - 93}).json()
    assert [r["value"] for r in aralik] == [25, 26, 27]
    eski = client.get("/readings", headers=panel, params={"since": now + 10}).json()
    assert eski == []


def test_son_olcumler(client, edge, panel):
    now = int(time.time())
    client.post("/ingest/batch", headers=edge, json=parti(readings=[
        olcum(sayac=1, value=21, ts=now - 20), olcum(sayac=2, value=22, ts=now - 10),
        olcum(sayac=2, metric="humidity", value=45, ts=now - 10), olcum(dev="hr01", metric="heart_rate",
                                                                         value=72, ts=now - 5)]))
    latest = {(r["device_id"], r["metric"]): r["value"]
              for r in client.get("/readings/latest", headers=panel).json()}
    assert latest == {("th01", "temperature"): 22, ("th01", "humidity"): 45, ("hr01", "heart_rate"): 72}


def test_butunluk_dogrulama(client, edge, panel):
    r = olcum(sayac=7, value=23.4)
    client.post("/ingest/batch", headers=edge, json=parti(readings=[r]))
    v = client.get(f"/readings/{r['id']}/verify", headers=panel).json()
    assert v["ok"] is True and v["stored_hash"] == v["computed_hash"] == r["hash"]

    # veritabanında değer değiştirilirse (ör. Supabase'te elle) özet tutmaz
    with Session(client.app.state.engine) as s:
        s.execute(update(ReadingRow).where(ReadingRow.id == r["id"]).values(value=99.9))
        s.commit()
    v = client.get(f"/readings/{r['id']}/verify", headers=panel).json()
    assert v["ok"] is False
    assert client.get("/readings/yok:1:x/verify", headers=panel).status_code == 404


def test_hash_bos_gelirse_doldurulur(client, edge, panel):
    r = {**olcum(sayac=8), "hash": ""}
    client.post("/ingest/batch", headers=edge, json=parti(readings=[r]))
    assert client.get(f"/readings/{r['id']}/verify", headers=panel).json()["ok"] is True


def test_ozetler_guncellenir(client, edge, panel):
    dk = int(time.time()) // 60 * 60 - 120
    ozet = {"device_id": "th01", "minute": dk, "metric": "temperature", "avg": 22.0, "min": 21.0,
            "max": 23.0, "count": 3}
    client.post("/ingest/batch", headers=edge, json=parti(aggregates=[ozet]))
    client.post("/ingest/batch", headers=edge, json=parti(aggregates=[{**ozet, "avg": 22.5, "count": 4}]))
    client.post("/ingest/batch", headers=edge, json=parti(aggregates=[{**ozet, "minute": dk + 60}]))
    rows = client.get("/aggregates", headers=panel, params={"device_id": "th01"}).json()
    assert [(a["minute"], a["avg"], a["count"]) for a in rows] == [(dk, 22.5, 4), (dk + 60, 22.0, 3)]
    assert client.get("/aggregates", headers=panel, params={"metric": "humidity"}).json() == []


# --- alarmlar ve güvenlik olayları -----------------------------------------------------------
def alarm(i, ts, dev="th01", resolved=False):
    return {"id": f"a{i}", "device_id": dev, "ts": ts, "rule": "temp_high", "level": "critical",
            "message": "Salon sıcaklığı 31 °C (> 30)", "resolved": resolved}


def test_alarmlar_ve_cozme(client, edge, panel):
    now = int(time.time())
    client.post("/ingest/batch", headers=edge,
                json=parti(alerts=[alarm(1, now - 30), alarm(2, now - 10), alarm(3, now - 20, dev="hr01")]))
    assert [a["id"] for a in client.get("/alerts", headers=panel).json()] == ["a2", "a3", "a1"]
    assert [a["id"] for a in client.get("/alerts", headers=panel, params={"device_id": "hr01"}).json()] == ["a3"]

    r = client.post("/alerts/a2/resolve", headers=panel)
    assert r.status_code == 200 and r.json()["resolved"] is True
    acik = client.get("/alerts", headers=panel, params={"resolved": "false"}).json()
    assert [a["id"] for a in acik] == ["a3", "a1"]
    assert client.post("/alerts/yok/resolve", headers=panel).status_code == 404

    # edge aynı alarmı tekrar gönderse de bulutta çözülmüş kalır
    client.post("/ingest/batch", headers=edge, json=parti(alerts=[alarm(2, now - 10)]))
    cozulmus = client.get("/alerts", headers=panel, params={"resolved": "true"}).json()
    assert [a["id"] for a in cozulmus] == ["a2"]


def test_guvenlik_olaylari(client, edge, panel):
    now = int(time.time())
    olaylar = [{"id": "e1", "ts": now - 5, "device_id": "th01", "kind": "replay", "protocol": "mqtt",
                "detail": "sayaç"},
               {"id": "e2", "ts": now - 1, "device_id": None, "kind": "bad_format", "protocol": "ble",
                "detail": ""}]
    res = client.post("/ingest/batch", headers=edge, json=parti(security_events=olaylar)).json()
    assert res == {"accepted": 2, "duplicates": 0}
    rows = client.get("/security-events", headers=panel).json()
    assert [e["id"] for e in rows] == ["e2", "e1"] and rows[0]["device_id"] is None
    assert len(client.get("/security-events", headers=panel, params={"limit": 1}).json()) == 1


# --- komutlar ---------------------------------------------------------------------------------
def test_komut_yasam_dongusu(client, panel, edge):
    r = client.post("/commands", headers=panel, json={"device_id": "lb01", "command": "power", "value": 0})
    assert r.status_code == 201
    cmd = r.json()
    assert cmd["id"] == 1 and cmd["status"] == "pending" and cmd["detail"] is None

    assert [c["id"] for c in client.get("/commands/pending", headers=edge).json()] == [1]
    r = client.post("/commands/1/status", headers=edge, json={"status": "sent"})
    assert r.json()["status"] == "sent"
    assert client.get("/commands/pending", headers=edge).json() == []
    client.post("/commands/1/status", headers=edge, json={"status": "acked"})
    # geç gelen eski bildirim durumu geri almaz
    assert client.post("/commands/1/status", headers=edge, json={"status": "sent"}).json()["status"] == "acked"
    assert client.get("/commands", headers=panel).json()[0]["status"] == "acked"


def test_komut_basarisiz_ve_sira(client, panel, edge):
    for v in (0, 1):
        client.post("/commands", headers=panel, json={"device_id": "pl01", "command": "power", "value": v})
    client.post("/commands", headers=panel, json={"device_id": "th01", "command": "period", "value": 5})
    client.post("/commands/2/status", headers=edge, json={"status": "failed", "detail": "zaman aşımı"})
    rows = client.get("/commands", headers=panel).json()
    assert [c["id"] for c in rows] == [3, 2, 1]
    assert rows[1]["status"] == "failed" and rows[1]["detail"] == "zaman aşımı"
    assert [c["id"] for c in client.get("/commands", headers=panel, params={"device_id": "pl01"}).json()] == [2, 1]
    assert client.post("/commands/99/status", headers=edge, json={"status": "sent"}).status_code == 404
    assert client.post("/commands/1/status", headers=edge, json={"status": "bilinmez"}).status_code == 422


@pytest.mark.parametrize("body, kod", [
    ({"device_id": "xx99", "command": "power", "value": 0}, 404),
    ({"device_id": "dr01", "command": "power", "value": 0}, 422),
    ({"device_id": "lb01", "command": "brightness", "value": 101}, 422),
    ({"device_id": "lb01", "command": "power"}, 422),
])
def test_hatali_komut(client, panel, body, kod):
    assert client.post("/commands", headers=panel, json=body).status_code == kod
