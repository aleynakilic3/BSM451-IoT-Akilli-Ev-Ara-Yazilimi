"""Sözleşme testleri: cihaz defteri, ortak modeller ve mock API, CONTRACTS.md'ye uyuyor mu?"""
import time

import pytest
from fastapi.testclient import TestClient

from cloud import mock_api
from common.crypto import envelope
from common.devices import CMD_COUNTER_BASE, DEVICES, METRICS, device_key, topic
from common.models import Reading, reading_hash


# --- Cihaz defteri ---------------------------------------------------------------
def test_cihaz_idleri_4_ascii_karakter():
    for dev_id, dev in DEVICES.items():
        assert dev_id == dev.id and len(dev_id.encode("ascii")) == 4


def test_payload_anahtarlari_tanimli():
    for dev in DEVICES.values():
        for key in dev.keys:
            assert key in METRICS


def test_topic_bicimi():
    assert topic("th01", "telemetry") == "ev/salon/th01/telemetry"
    assert topic("mo01", "cmd") == "ev/koridor/mo01/cmd"


def test_anahtar_envden_okunur(monkeypatch):
    monkeypatch.setenv("KEY_TH01", "00" * 16)
    assert device_key("th01") == bytes(16)
    monkeypatch.delenv("KEY_TH01")
    with pytest.raises(KeyError):
        device_key("th01")


def test_komut_zarfi_ust_bit():
    """Komut sayacı 2^63'ten başlar; zarf bunu taşıyabilmeli."""
    key = bytes(range(16))
    paket = envelope.seal(key, "lb01", CMD_COUNTER_BASE + 1, {"id": 1, "c": "power", "v": 0})
    baslik, veri = envelope.open(key, paket)
    assert baslik.counter >= CMD_COUNTER_BASE
    assert veri == {"id": 1, "c": "power", "v": 0}


def test_reading_hash_degisince_bozulur():
    r = Reading(id="th01:1:temperature", device_id="th01", ts=1, metric="temperature", value=23.4)
    h = reading_hash(r)
    assert len(h) == 64
    r.value = 23.5
    assert reading_hash(r) != h


# --- Mock API ----------------------------------------------------------------------
@pytest.fixture(scope="module")
def client():
    return TestClient(mock_api.app)


@pytest.fixture(scope="module")
def auth(client):
    r = client.post("/auth/token", json={"username": mock_api.USER, "password": mock_api.PASSWORD})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def test_health_tokensiz(client):
    assert client.get("/health").json()["status"] == "ok"


def test_tokensiz_401(client):
    assert client.get("/devices").status_code == 401
    assert client.get("/devices", headers={"Authorization": "Bearer bozuk"}).status_code == 401


def test_yanlis_parola_401(client):
    assert client.post("/auth/token", json={"username": "admin", "password": "x"}).status_code == 401


def test_cihazlar(client, auth):
    rows = client.get("/devices", headers=auth).json()
    assert {d["id"] for d in rows} == set(DEVICES)
    assert all(d["status"] in ("online", "offline") for d in rows)


def test_olcumler_filtre_ve_sira(client, auth):
    rows = client.get("/readings", headers=auth,
                      params={"device_id": "th01", "metric": "temperature"}).json()
    assert rows and all(r["device_id"] == "th01" and r["metric"] == "temperature" for r in rows)
    assert [r["ts"] for r in rows] == sorted(r["ts"] for r in rows)


def test_butunluk_dogrulama(client, auth):
    rid = client.get("/readings/latest", headers=auth).json()[0]["id"]
    assert client.get(f"/readings/{rid}/verify", headers=auth).json()["ok"] is True


def test_ozetler(client, auth):
    rows = client.get("/aggregates", headers=auth, params={"device_id": "th01"}).json()
    assert rows and all(r["min"] <= r["avg"] <= r["max"] for r in rows)


def test_alarm_cozme(client, auth):
    alarm = client.get("/alerts", headers=auth).json()[0]
    r = client.post(f"/alerts/{alarm['id']}/resolve", headers=auth)
    assert r.json()["resolved"] is True


def test_komut_yasam_dongusu(client, auth):
    r = client.post("/commands", headers=auth,
                    json={"device_id": "lb01", "command": "power", "value": 0})
    assert r.status_code == 201 and r.json()["status"] == "pending"
    cmd_id = r.json()["id"]
    time.sleep(3.1)
    rows = client.get("/commands", headers=auth, params={"device_id": "lb01"}).json()
    assert next(c for c in rows if c["id"] == cmd_id)["status"] == "acked"


@pytest.mark.parametrize("body, kod", [
    ({"device_id": "xx99", "command": "power", "value": 0}, 404),
    ({"device_id": "dr01", "command": "power", "value": 0}, 422),
    ({"device_id": "lb01", "command": "brightness", "value": 101}, 422),
])
def test_hatali_komut(client, auth, body, kod):
    assert client.post("/commands", headers=auth, json=body).status_code == kod


def test_guvenlik_olaylari(client, auth):
    kinds = {e["kind"] for e in client.get("/security-events", headers=auth).json()}
    assert kinds <= {"replay", "bad_tag", "unknown_device", "bad_format"}
