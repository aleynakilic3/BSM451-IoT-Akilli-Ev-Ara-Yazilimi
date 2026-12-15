"""Buluta aktarım (#8): edge -> outbox -> bulut API, komutların buluttan edge'e gelişi.

Gerçek edge çekirdeği (geçici SQLite) + gerçek bulut API (ayrı geçici SQLite) aynı süreçte:
httpx.ASGITransport istekleri ağa çıkmadan doğrudan FastAPI uygulamasına verir.
pytest-asyncio yok: her test senaryosunu asyncio.run() ile çalıştırır.
"""
import asyncio
import time

import httpx
import pytest

from cloud.api.config import Settings
from cloud.api.db.database import create_tables, make_engine
from cloud.api.main import create_app
from common.crypto import envelope
from common.devices import DEVICES
from common.models import Reading, reading_hash
from edge import core
from edge.uplink import outbox as outbox_mod
from edge.uplink.client import CloudClient, CloudUnavailable
from edge.uplink.service import Uplink

KEYS = {d: bytes([i]) * 16 for i, d in enumerate(DEVICES, start=1)}
SECRET = "test-jwt-gizli-anahtar-en-az-32-karakter!"


def bulut_uygulamasi(tmp_path):
    s = Settings(f"sqlite:///{tmp_path / 'cloud.db'}", SECRET, 15, "admin", "panel-parola",
                 "edge-01", "edge-parola")
    app = create_app(s)
    app.state.engine = make_engine(s.database_url)     # lifespan'in yaptığı iş
    create_tables(app.state.engine)
    return app


class KapaliBulut(httpx.AsyncBaseTransport):
    """İnternet yokmuş gibi: her istek bağlantı hatası verir."""
    async def handle_async_request(self, request):
        raise httpx.ConnectError("bağlantı yok", request=request)


def calistir(tmp_path, senaryo):
    app = bulut_uygulamasi(tmp_path)
    transport = httpx.ASGITransport(app=app)

    async def ana():
        now = time.time()
        edge = await core.init(str(tmp_path / "edge.db"), keys=KEYS, clock=lambda: now)
        client = CloudClient("http://bulut", "edge-01", "edge-parola", transport=transport)
        uplink = Uplink(edge, client)
        await uplink.outbox.setup()
        async with httpx.AsyncClient(transport=transport, base_url="http://bulut") as panel:
            tok = (await panel.post("/auth/token", json={"username": "admin", "password": "panel-parola"})).json()
            panel.headers["Authorization"] = f"Bearer {tok['access_token']}"
            try:
                return await senaryo(edge, uplink, panel, int(now))
            finally:
                await client.close()
                await core.close()
    return asyncio.run(ana())


def paket(dev, sayac, veri, ts):
    return envelope.seal(KEYS[dev], dev, sayac, veri, timestamp=ts)


# --- veri aktarımı --------------------------------------------------------------------------
def test_olcum_buluta_ulasir(tmp_path):
    async def s(edge, uplink, panel, now):
        assert await core.ingest(paket("th01", 1000, {"t": 23.4, "h": 41}, now), "mqtt") == "ok"
        assert await core.ingest(paket("hr01", 5, {"bpm": 72}, now), "ble") == "ok"
        assert await uplink.sync_once() == 1
        rows = (await panel.get("/readings", params={"since": 0})).json()
        cihazlar = {d["id"]: d for d in (await panel.get("/devices")).json()}
        dogrula = (await panel.get("/readings/th01:1000:temperature/verify")).json()
        return rows, cihazlar, dogrula

    rows, cihazlar, dogrula = calistir(tmp_path, s)
    assert sorted(r["id"] for r in rows) == ["hr01:5:heart_rate", "th01:1000:humidity", "th01:1000:temperature"]
    r = next(r for r in rows if r["metric"] == "temperature")
    assert r["value"] == 23.4 and r["hash"] == reading_hash(Reading(**{**r, "hash": ""}))
    assert dogrula["ok"] is True                      # edge'in hash'i bulutta da tutuyor
    assert cihazlar["th01"]["status"] == "online" and cihazlar["mo01"]["status"] == "unknown"


def test_ikinci_kez_gonderilmez(tmp_path):
    async def s(edge, uplink, panel, now):
        await core.ingest(paket("th01", 1, {"t": 22.0}, now), "mqtt")
        assert await uplink.sync_once() == 1
        assert await uplink.sync_once() == 0          # yeni bir şey yok, cihazlar da aynı
        await core.ingest(paket("th01", 2, {"t": 22.5}, now), "mqtt")
        assert await uplink.sync_once() == 1
        return (await panel.get("/readings", params={"since": 0})).json()

    assert [r["value"] for r in calistir(tmp_path, s)] == [22.0, 22.5]


def test_reddedilen_paket_guvenlik_olayi_olarak_gider(tmp_path):
    async def s(edge, uplink, panel, now):
        p = paket("th01", 1, {"t": 22.0}, now)
        await core.ingest(p, "mqtt")
        assert await core.ingest(p, "mqtt") == "replay"
        bozuk = bytearray(paket("th01", 2, {"t": 22.0}, now))
        bozuk[30] ^= 1
        assert await core.ingest(bytes(bozuk), "mqtt") == "bad_tag"
        await uplink.sync_once()
        return (await panel.get("/security-events")).json(), (await panel.get("/readings", params={"since": 0})).json()

    olaylar, olcumler = calistir(tmp_path, s)
    assert sorted(e["kind"] for e in olaylar) == ["bad_tag", "replay"]
    assert len(olcumler) == 1


def test_alarm_buluta_gider(tmp_path):
    async def s(edge, uplink, panel, now):
        await core.set_status("hr01", "online")
        await core.set_status("hr01", "offline")      # edge "offline" alarmı üretir
        await uplink.sync_once()
        return (await panel.get("/alerts")).json()

    alarmlar = calistir(tmp_path, s)
    assert [(a["device_id"], a["rule"], a["resolved"]) for a in alarmlar] == [("hr01", "offline", False)]


def test_bulut_yokken_outboxta_bekler(tmp_path):
    async def s(edge, uplink, panel, now):
        gercek = uplink.client
        uplink.client = CloudClient("http://bulut", "edge-01", "edge-parola", transport=KapaliBulut())
        for i in range(3):
            await core.ingest(paket("th01", 10 + i, {"t": 20.0 + i}, now), "mqtt")
            with pytest.raises(CloudUnavailable):
                await uplink.sync_once()
        bekleyen = await uplink.outbox.count_waiting()
        await uplink.client.close()

        uplink.client = gercek                        # internet geri geldi
        gonderilen = await uplink.sync_once()
        return bekleyen, gonderilen, await uplink.outbox.count_waiting(), \
            (await panel.get("/readings", params={"since": 0})).json()

    bekleyen, gonderilen, kalan, rows = calistir(tmp_path, s)
    assert bekleyen == 3 and gonderilen == 3 and kalan == 0
    assert [r["value"] for r in rows] == [20.0, 21.0, 22.0]       # sıra korunur, kayıp yok


def test_buyuk_veri_partilere_bolunur(tmp_path, monkeypatch):
    monkeypatch.setattr(outbox_mod, "BATCH_LIMIT", 4)

    async def s(edge, uplink, panel, now):
        for i in range(5):                            # 5 paket x 2 metrik = 10 ölçüm
            await core.ingest(paket("th01", 100 + i, {"t": 20.0 + i, "h": 40 + i}, now), "mqtt")
        gonderilen = await uplink.sync_once()
        return gonderilen, (await panel.get("/readings", params={"since": 0})).json()

    gonderilen, rows = calistir(tmp_path, s)
    assert gonderilen == 3 and len(rows) == 10


def test_bulut_reddederse_kuyruk_tikanmaz(tmp_path):
    async def s(edge, uplink, panel, now):
        await uplink.outbox.db.db.execute("INSERT INTO outbox (payload) VALUES (?)", ('{"edge_id": "edge-99"}',))
        await uplink.outbox.db.commit()
        await core.ingest(paket("th01", 1, {"t": 22.0}, now), "mqtt")
        gonderilen = await uplink.sync_once()
        async with uplink.outbox.db.db.execute("SELECT sent FROM outbox ORDER BY id") as cur:
            durumlar = [r[0] async for r in cur]
        return gonderilen, durumlar

    gonderilen, durumlar = calistir(tmp_path, s)
    assert gonderilen == 1 and durumlar == [-1, 1]


def test_edge_yeniden_baslasa_da_tekrar_gondermez(tmp_path):
    async def s(edge, uplink, panel, now):
        await core.ingest(paket("th01", 1, {"t": 22.0}, now), "mqtt")
        await uplink.sync_once()
        # edge kapanıp açılıyor: yeni çekirdek, yeni Uplink (bellek sıfır), aynı edge.db
        await core.close()
        edge2 = await core.init(str(tmp_path / "edge.db"), keys=KEYS, clock=lambda: now)
        uplink2 = Uplink(edge2, uplink.client)
        await uplink2.outbox.setup()
        await uplink2.sync_once()                     # yalnızca cihaz durumu gider
        await core.ingest(paket("th01", 2, {"t": 23.0}, now), "mqtt")
        await uplink2.sync_once()
        return (await panel.get("/readings", params={"since": 0})).json()

    assert [r["value"] for r in calistir(tmp_path, s)] == [22.0, 23.0]


# --- komutlar ----------------------------------------------------------------------------------
def test_komut_buluttan_cihaza_ve_geri(tmp_path):
    async def s(edge, uplink, panel, now):
        r = await panel.post("/commands", json={"device_id": "pl01", "command": "power", "value": 0})
        cmd_id = r.json()["id"]
        await uplink.commands_once()
        await uplink.commands_once()                  # aynı komut ikinci kez alınmaz
        yerel = await edge.db.commands()
        durumlar = []

        zarf = await core.next_command("pl01")        # HTTP priz komutu çekti -> sent
        await uplink.commands_once()
        durumlar.append((await panel.get("/commands")).json()[0]["status"])

        _, komut = envelope.open(KEYS["pl01"], zarf)
        ack = paket("pl01", 500, {"id": komut["id"], "ok": True}, now)
        assert await core.ingest(ack, "http", "ack") == "ok"
        await uplink.commands_once()
        durumlar.append((await panel.get("/commands")).json()[0]["status"])
        return cmd_id, yerel, komut, durumlar

    cmd_id, yerel, komut, durumlar = calistir(tmp_path, s)
    assert [(c.id, c.device_id, c.command, c.value, c.status) for c in yerel] == [(cmd_id, "pl01", "power", 0, "pending")]
    assert komut == {"id": cmd_id, "c": "power", "v": 0}
    assert durumlar == ["sent", "acked"]


def test_ack_gelmezse_bulutta_failed(tmp_path):
    async def s(edge, uplink, panel, now):
        await panel.post("/commands", json={"device_id": "lb01", "command": "brightness", "value": 30})
        await uplink.commands_once()
        await core.next_command("lb01")
        edge.clock = lambda: now + 31                 # 30 sn geçti, ACK yok
        await core.expire_commands()
        await uplink.commands_once()
        return (await panel.get("/commands")).json()[0]

    c = calistir(tmp_path, s)
    assert c["status"] == "failed" and c["detail"] == "zaman aşımı"


def test_ayni_numarali_yerel_komut_varsa_failed(tmp_path):
    async def s(edge, uplink, panel, now):
        await core.enqueue_command("pl01", "power", 1)     # edge.cli ile elle konmuş komut (id 1)
        await panel.post("/commands", json={"device_id": "lb01", "command": "power", "value": 0})
        await uplink.commands_once()
        return (await panel.get("/commands")).json()[0], await edge.db.commands()

    bulut, yerel = calistir(tmp_path, s)
    assert bulut["status"] == "failed" and "aynı numaralı" in bulut["detail"]
    assert [(c.id, c.device_id) for c in yerel] == [(1, "pl01")]


def test_token_gecersizse_yeniden_giris(tmp_path):
    async def s(edge, uplink, panel, now):
        await uplink.client.login()
        uplink.client._token = "bozuk-token"          # ör. bulutta JWT_SECRET değişti
        await uplink.commands_once()
        return uplink.client._token

    assert calistir(tmp_path, s) != "bozuk-token"


def test_yanlis_edge_parolasi(tmp_path):
    async def s(edge, uplink, panel, now):
        await core.ingest(paket("th01", 1, {"t": 22.0}, now), "mqtt")
        uplink.client._secret = "yanlis"
        with pytest.raises(CloudUnavailable, match="EDGE_SECRET"):
            await uplink.sync_once()
        return await uplink.outbox.count_waiting()

    assert calistir(tmp_path, s) == 1                 # veri kaybolmaz, outbox'ta bekler


# --- açma / kapama ---------------------------------------------------------------------------------
def test_edge_secret_yoksa_aktarim_kapali(tmp_path, monkeypatch):
    monkeypatch.delenv("EDGE_SECRET", raising=False)

    async def ana():
        edge = await core.init(str(tmp_path / "edge.db"), keys=KEYS)
        try:
            return Uplink.from_env(edge)
        finally:
            await core.close()
    assert asyncio.run(ana()) is None


def test_donguler_baslar_ve_durur(tmp_path):
    async def s(edge, uplink, panel, now):
        await core.ingest(paket("th01", 1, {"t": 22.0}, now), "mqtt")
        uplink.interval = 0.05
        await uplink.start()
        for _ in range(100):
            await asyncio.sleep(0.05)
            if (await panel.get("/readings", params={"since": 0})).json():
                break
        await uplink.stop()
        return uplink.online, (await panel.get("/readings", params={"since": 0})).json()

    online, rows = calistir(tmp_path, s)
    assert online is True and len(rows) == 1
