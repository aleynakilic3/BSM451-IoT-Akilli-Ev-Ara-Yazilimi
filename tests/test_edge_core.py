"""Edge çekirdeği (#6): çöz/doğrula, replay koruması, SQLite, komut kuyruğu ve ACK.

Gerçek edge/core.py + geçici SQLite dosyası kullanılır; broker gerekmez.
pytest-asyncio yok: her test kendi senaryosunu asyncio.run() ile çalıştırır.
"""
import asyncio
import struct

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from common.crypto import envelope
from common.devices import CMD_COUNTER_BASE, DEVICES
from common.models import reading_hash
from devices import attack
from devices.http_plug import HttpPlug
from edge import core
from edge.adapters import ble_adapter, http_adapter
from edge.adapters.mqtt_adapter import MqttAdapter, parse_topic

NOW = 1_800_000_000
KEYS = {d: bytes([i]) * 16 for i, d in enumerate(DEVICES, start=1)}


class Saat:
    def __init__(self, t=NOW):
        self.t = float(t)

    def __call__(self):
        return self.t


@pytest.fixture
def saat():
    return Saat()


@pytest.fixture
def db_yolu(tmp_path):
    return str(tmp_path / "edge.db")


def calistir(db_yolu, saat, senaryo, keys=KEYS):
    """core'u başlatır, senaryo(edge)'yi çalıştırır, kapatır."""
    async def ana():
        edge = await core.init(db_yolu, keys=keys, clock=saat)
        try:
            return await senaryo(edge)
        finally:
            await core.close()
    return asyncio.run(ana())


def paket(dev="th01", sayac=1_000, veri=None, zaman=NOW, key=None):
    return envelope.seal(key or KEYS[dev], dev, sayac, veri or {"t": 23.4, "h": 41}, timestamp=zaman)


# --- kabul ve kayıt ------------------------------------------------------------------
def test_gecerli_paket_kaydedilir(db_yolu, saat):
    async def s(edge):
        assert await core.ingest(paket(), "mqtt") == "ok"
        return await edge.db.readings(), await edge.db.devices()

    okumalar, cihazlar = calistir(db_yolu, saat, s)
    assert sorted((r.metric, r.value) for r in okumalar) == [("humidity", 41.0), ("temperature", 23.4)]
    r = next(r for r in okumalar if r.metric == "temperature")
    assert r.id == "th01:1000:temperature" and r.ts == NOW and r.flag is None
    assert r.hash == reading_hash(r.model_copy(update={"hash": ""}))
    th = next(d for d in cihazlar if d.id == "th01")
    assert th.status == "online" and th.last_seen == NOW


def test_aralik_disi_ve_yabanci_anahtar(db_yolu, saat):
    async def s(edge):
        assert await core.ingest(paket(veri={"t": 200, "h": "x", "zz": 5}), "mqtt") == "ok"
        return await edge.db.readings()

    okumalar = calistir(db_yolu, saat, s)
    assert [(r.metric, r.flag) for r in okumalar] == [("temperature", "out_of_range")]


def test_bool_degerler_0_1_olur(db_yolu, saat):
    async def s(edge):
        assert await core.ingest(paket("mo01", veri={"m": True}), "mqtt") == "ok"
        return await edge.db.readings()

    assert [r.value for r in calistir(db_yolu, saat, s)] == [1.0]


# --- bölüm 13: her saldırı doğru türde reddedilir -----------------------------------
@pytest.mark.parametrize("saldiri", attack.build_attacks(paket()), ids=lambda a: a.name)
def test_saldirilar(db_yolu, saat, saldiri):
    async def s(edge):
        assert await core.ingest(paket(), "mqtt") == "ok"
        sonuc = await core.ingest(saldiri.packet, "mqtt")
        return sonuc, await edge.db.security_events(), await edge.db.readings()

    sonuc, olaylar, okumalar = calistir(db_yolu, saat, s)
    assert sonuc == saldiri.expected
    assert [(e.kind, e.protocol) for e in olaylar] == [(saldiri.expected, "mqtt")]
    assert len(okumalar) == 2                    # yalnızca meşru paketin 2 ölçümü


def test_eski_paket_replay(db_yolu, saat):
    async def s(edge):
        r1 = await core.ingest(paket(zaman=NOW - 61), "http")
        r2 = await core.ingest(paket(sayac=2_000, zaman=NOW + 61), "http")
        r3 = await core.ingest(paket(sayac=3_000, zaman=NOW - 60), "http")   # sınırda: kabul
        return r1, r2, r3, await edge.db.security_events()

    r1, r2, r3, olaylar = calistir(db_yolu, saat, s)
    assert (r1, r2, r3) == ("replay", "replay", "ok")
    assert all("zaman farkı" in e.detail for e in olaylar)


def test_kucuk_sayac_replay(db_yolu, saat):
    async def s(edge):
        assert await core.ingest(paket(sayac=10), "mqtt") == "ok"
        assert await core.ingest(paket(sayac=9), "mqtt") == "replay"
        assert await core.ingest(paket(sayac=10), "mqtt") == "replay"
        assert await core.ingest(paket(sayac=11), "mqtt") == "ok"
        return edge.last_counter["th01"]

    assert calistir(db_yolu, saat, s) == 11


def test_saldirilar_sayaci_bozmaz(db_yolu, saat):
    """Tag doğrulanmadan sayaç güncellenmez: başlığı değiştirilmiş paket sayacı ileri atamaz."""
    async def s(edge):
        p = paket()
        await core.ingest(p, "mqtt")
        for a in attack.build_attacks(p):
            await core.ingest(a.packet, "mqtt")
        return edge.last_counter["th01"], await core.ingest(paket(sayac=1_001), "mqtt")

    assert calistir(db_yolu, saat, s) == (1_000, "ok")


def test_sayac_yeniden_baslatmada_korunur(db_yolu, saat):
    """Edge kapanıp açılınca eski paket yine replay sayılır (sayaç SQLite'ta)."""
    p = paket(sayac=5_000)
    calistir(db_yolu, saat, lambda e: core.ingest(p, "mqtt"))

    async def s(edge):
        return edge.last_counter.get("th01"), await core.ingest(p, "mqtt")

    assert calistir(db_yolu, saat, s) == (5_000, "replay")


def test_anahtari_olmayan_cihaz_unknown(db_yolu, saat):
    anahtarlar = {k: v for k, v in KEYS.items() if k != "hr01"}

    async def s(edge):
        return await core.ingest(paket("hr01", veri={"bpm": 70}), "ble")

    assert calistir(db_yolu, saat, s, keys=anahtarlar) == "unknown_device"


def test_yanlis_anahtar_bad_tag(db_yolu, saat):
    async def s(edge):
        return await core.ingest(paket(key=bytes(16)), "mqtt")

    assert calistir(db_yolu, saat, s) == "bad_tag"


def test_json_nesne_degilse_bad_format(db_yolu, saat):
    async def s(edge):
        p = envelope.seal(KEYS["th01"], "th01", 1, [1, 2], timestamp=NOW)
        return await core.ingest(p, "mqtt"), edge.last_counter.get("th01")

    assert calistir(db_yolu, saat, s) == ("bad_format", None)


def test_bos_ve_kisa_paket_bad_format(db_yolu, saat):
    async def s(edge):
        a = await core.ingest(b"", "http")
        b = await core.ingest(b"\x02" + bytes(40), "http")       # yanlış sürüm
        return a, b, [e.device_id for e in await edge.db.security_events()]

    a, b, cihazlar = calistir(db_yolu, saat, s)
    assert (a, b) == ("bad_format", "bad_format") and cihazlar == [None, None]


def test_es_zamanli_kopyalardan_yalniz_biri_kabul(db_yolu, saat):
    """QoS 1 aynı paketi iki kez getirebilir; kilit sayesinde yalnızca biri geçer."""
    async def s(edge):
        p = paket()
        return sorted(await asyncio.gather(*(core.ingest(p, "mqtt") for _ in range(5))))

    assert calistir(db_yolu, saat, s) == ["ok", "replay", "replay", "replay", "replay"]


def test_init_olmadan_hata():
    with pytest.raises(RuntimeError, match="init"):
        asyncio.run(core.ingest(paket(), "mqtt"))


# --- komutlar ve ACK (bölüm 8) ---------------------------------------------------------
def test_komut_sifreli_gider_ve_ack_ile_onaylanir(db_yolu, saat):
    async def s(edge):
        c = await core.enqueue_command("lb01", "power", 0)
        assert c.status == "pending"
        z = await core.next_command("lb01")
        assert await core.next_command("lb01") is None          # en fazla bir kez
        h, veri = envelope.open(KEYS["lb01"], z)
        assert veri == {"id": c.id, "c": "power", "v": 0}
        assert h.device_id == "lb01" and h.counter > CMD_COUNTER_BASE and h.timestamp == NOW
        assert (await edge.db.command(c.id)).status == "sent"
        ack = paket("lb01", sayac=7, veri={"id": c.id, "ok": True})
        assert await core.ingest(ack, "mqtt", "ack") == "ok"
        return await edge.db.command(c.id), await edge.db.readings()

    c, okumalar = calistir(db_yolu, saat, s)
    assert c.status == "acked" and okumalar == []           # ACK ölçüm değildir


def test_basarisiz_ack(db_yolu, saat):
    async def s(edge):
        c = await core.enqueue_command("pl01", "power", 1)
        await core.next_command("pl01")
        ack = paket("pl01", veri={"id": c.id, "ok": False, "err": "geçersiz değer"})
        assert await core.ingest(ack, "http", "ack") == "ok"
        return await edge.db.command(c.id)

    c = calistir(db_yolu, saat, s)
    assert (c.status, c.detail) == ("failed", "geçersiz değer")


def test_baska_cihazin_ack_i_eslesmez(db_yolu, saat):
    async def s(edge):
        c = await core.enqueue_command("lb01", "power", 1)
        await core.next_command("lb01")
        ack = paket("th01", veri={"id": c.id, "ok": True})
        assert await core.ingest(ack, "mqtt", "ack") == "ok"
        return await edge.db.command(c.id)

    assert calistir(db_yolu, saat, s).status == "sent"


def test_komut_sayaci_artar(db_yolu, saat):
    async def s(edge):
        sayaclar = []
        for v in (0, 1, 0):
            await core.enqueue_command("pl01", "power", v)
            sayaclar.append(envelope.parse_header(await core.next_command("pl01")).counter)
        return sayaclar

    a, b, c = calistir(db_yolu, saat, s)
    assert CMD_COUNTER_BASE < a < b < c


def test_zaman_asimi(db_yolu, saat):
    async def s(edge):
        c = await core.enqueue_command("pl01", "power", 0)
        await core.next_command("pl01")
        saat.t += 20
        assert await core.expire_commands() == []
        saat.t += 11
        assert [x.id for x in await core.expire_commands()] == [c.id]
        return await edge.db.command(c.id)

    c = calistir(db_yolu, saat, s)
    assert (c.status, c.detail) == ("failed", "zaman aşımı")


@pytest.mark.parametrize("dev,kom,deger", [
    ("zz99", "power", 0), ("dr01", "power", 0), ("lb01", "brightness", 101), ("lb01", "power", True),
])
def test_gecersiz_komut_reddedilir(db_yolu, saat, dev, kom, deger):
    async def s(edge):
        with pytest.raises(ValueError):
            await core.enqueue_command(dev, kom, deger)

    calistir(db_yolu, saat, s)


# --- durum (status topic'i) ------------------------------------------------------------
def test_offline_alarm(db_yolu, saat):
    async def s(edge):
        await core.set_status("th01", "online")
        await core.set_status("th01", "offline")
        await core.set_status("th01", "offline")          # ikinci kez alarm yok
        await core.set_status("zz99", "offline")           # bilinmeyen cihaz yok sayılır
        return await edge.db.alerts(), await edge.db.devices()

    alarmlar, cihazlar = calistir(db_yolu, saat, s)
    assert [(a.device_id, a.rule, a.level) for a in alarmlar] == [("th01", "offline", "warning")]
    assert next(d for d in cihazlar if d.id == "th01").status == "offline"


# --- adaptörlerle birlikte (uçtan uca, ağsız) -------------------------------------------
def test_mqtt_topic_ayristirma():
    assert parse_topic("ev/salon/th01/telemetry") == ("th01", "telemetry")
    assert parse_topic("ev/salon/th01") is None and parse_topic("x/salon/th01/ack") is None


def test_mqtt_adaptoru_cekirdege_verir(db_yolu, saat):
    adaptor = MqttAdapter()

    async def s(edge):
        a = await adaptor.handle("ev/salon/th01/telemetry", paket())
        b = await adaptor.handle("ev/salon/th01/telemetry", paket())
        await adaptor.handle("ev/salon/th01/status", b"online")
        c = await adaptor.handle("ev/salon/th01/telemetry", bytes(2000))   # çok büyük: atılır
        d = await adaptor.handle("baska/topic", b"x")
        return a, b, c, d, await edge.db.devices()

    a, b, c, d, cihazlar = calistir(db_yolu, saat, s)
    assert (a, b, c, d) == ("ok", "replay", None, None)
    assert next(x for x in cihazlar if x.id == "th01").status == "online"


def test_mqtt_komut_yayini(db_yolu, saat):
    class SahteIstemci:
        def __init__(self):
            self.yayinlar = []

        def is_connected(self):
            return True

        def publish(self, t, p, qos):
            self.yayinlar.append((t, p, qos))

    adaptor = MqttAdapter()
    adaptor.client = SahteIstemci()

    async def s(edge):
        await core.enqueue_command("lb01", "brightness", 40)
        await core.enqueue_command("pl01", "power", 0)          # HTTP cihazı: MQTT'den gitmez
        return await adaptor.publish_pending()

    assert calistir(db_yolu, saat, s) == 1
    t, p, qos = adaptor.client.yayinlar[0]
    assert t == "ev/salon/lb01/cmd" and qos == 1
    assert envelope.open(KEYS["lb01"], p)[1]["c"] == "brightness"


def test_ble_adaptoru_ile(db_yolu, saat):
    dr = paket("dr01", veri={"o": 1, "bat": 90})
    adv = bytes([2, 1, 6, 3 + len(dr), 0xFF, 0xFF, 0xFF]) + dr

    async def s(edge):
        sonuc = await ble_adapter.BleProtocol()._ingest(ble_adapter.parse_adv(adv), ("127.0.0.1", 1))
        return sonuc, await edge.db.readings("dr01")

    sonuc, okumalar = calistir(db_yolu, saat, s)
    assert sonuc == "ok" and {r.metric for r in okumalar} == {"door", "battery"}


def test_http_priz_gercek_cekirdekle(db_yolu):
    """Aleyna'nın priz simülatörü + HTTP adaptörü + gerçek çekirdek: telemetri, komut, ACK."""
    import time as _time
    keys = dict(KEYS)
    app = FastAPI()
    app.include_router(http_adapter.router)

    async def baslat():
        await core.init(db_yolu, keys=keys)

    with TestClient(app) as client:
        client.portal.call(baslat)
        try:
            priz = HttpPlug(keys["pl01"], client, seed=1)
            assert priz.send_telemetry() == 204
            c = client.portal.call(core.enqueue_command, "pl01", "power", 0)
            assert priz.poll_command() is True and priz.on == 0
            assert priz.poll_command() is False                         # kuyruk boş: 204
            edge = core.get()
            komut = client.portal.call(edge.db.command, c.id)
            okumalar = client.portal.call(edge.db.readings, "pl01")
            # tekrar gönderilen telemetri (replay) -> 409
            eski = envelope.seal(keys["pl01"], "pl01", 1, {"on": 1, "p": 5.0})
            assert client.post("/ingest/http", content=eski,
                               headers={"Content-Type": "application/octet-stream"}).status_code == 409
        finally:
            client.portal.call(core.close)
    assert komut.status == "acked"
    son = max(okumalar, key=lambda r: int(r.id.split(":")[1]))
    assert son.metric in ("state", "power") and abs(son.ts - _time.time()) < 5
    assert {(r.metric, r.value) for r in okumalar if r.id.split(":")[1] == son.id.split(":")[1]} \
        == {("state", 0.0), ("power", 0.0)}


def test_main_saglik_ucu(db_yolu):
    from edge.main import create_app
    with TestClient(create_app(db_yolu, mqtt=False, ble=False)) as client:
        assert client.get("/health").json()["status"] == "ok"
        bos = bytes(10)
        assert client.post("/ingest/http", content=bos).status_code == 400
        assert client.get("/cmd/pl01").status_code == 204


def test_saldiri_basligi_sayaci_8_bayt():
    """Zarf düzeni değişirse attack.py ve çekirdek birlikte güncellenmeli."""
    p = paket(sayac=123)
    assert struct.unpack(">Q", p[5:13])[0] == 123
