"""#10: işleme modülü (process / flush) edge çekirdeğine bağlı mı?

Akış (CONTRACTS.md bölüm 10):
    zarf -> core.ingest() -> doğrula + replay kontrolü -> Processor.process() -> SQLite
    edge/main.py her 10 sn -> core.flush() -> açık dakika özetleri kapanır -> SQLite
    outbox SQLite'tan alır -> POST /ingest/batch -> bulut

Gerçek edge/core.py + geçici SQLite; son test gerçek bulut API'sini de kullanır (ağsız).
pytest-asyncio yok: her test senaryosunu asyncio.run() ile çalıştırır.
"""
import asyncio

import httpx

from common.crypto import envelope
from common.devices import DEVICES
from edge import core
from edge import main as edge_main
from edge.uplink.client import CloudClient
from edge.uplink.service import Uplink
from tests.test_uplink import bulut_uygulamasi

NOW = 1_800_000_000          # bir dakikanın tam başı, Türkiye saatiyle gündüz (11:00)
KEYS = {d: bytes([i]) * 16 for i, d in enumerate(DEVICES, start=1)}


class Saat:
    """Testte zamanı elle ilerletmek için (edge.clock yerine)."""
    def __init__(self, t=NOW):
        self.t = float(t)

    def __call__(self):
        return self.t


def calistir(tmp_path, senaryo):
    saat = Saat()

    async def ana():
        edge = await core.init(str(tmp_path / "edge.db"), keys=KEYS, clock=saat)
        try:
            return await senaryo(edge, saat)
        finally:
            await core.close()
    return asyncio.run(ana())


def paket(veri, sayac, zaman, dev="th01", key=None):
    return envelope.seal(key or KEYS[dev], dev, sayac, veri, timestamp=zaman)


# --- process(): her doğrulanmış telemetride --------------------------------------------
def test_ayni_deger_tekrar_kaydedilmez(tmp_path):
    """Deadband filtresi: değişmeyen değer ikinci kez ölçüm olarak yazılmaz."""
    async def s(edge, saat):
        assert await core.ingest(paket({"t": 23.4, "h": 41}, 1, NOW), "mqtt") == "ok"
        assert await core.ingest(paket({"t": 23.4, "h": 41}, 2, NOW + 5), "mqtt") == "ok"
        return await edge.db.readings()

    okumalar = calistir(tmp_path, s)
    assert sorted(r.id for r in okumalar) == ["th01:1:humidity", "th01:1:temperature"]
    assert all(r.hash for r in okumalar)          # hash'i edge doldurur


def test_sicaklik_alarmi_kenar_tetiklemeli(tmp_path):
    """29 -> 31 -> 31 -> 29 -> 31: iki temp_high alarmı (sözleşmedeki örnek)."""
    async def s(edge, saat):
        for i, t in enumerate([29, 31, 31, 29, 31], start=1):
            assert await core.ingest(paket({"t": t, "h": 40}, i, NOW + i), "mqtt") == "ok"
        return await edge.db.alerts()

    alarmlar = calistir(tmp_path, s)
    assert [(a.device_id, a.rule, a.level) for a in alarmlar] == [("th01", "temp_high", "critical")] * 2


def test_nabiz_alarmi_ble_ile(tmp_path):
    async def s(edge, saat):
        assert await core.ingest(paket({"bpm": 130}, 1, NOW, dev="hr01"), "ble") == "ok"
        return await edge.db.alerts()

    assert [(a.device_id, a.rule) for a in calistir(tmp_path, s)] == [("hr01", "hr_high")]


def test_reddedilen_paket_islenmez(tmp_path):
    """Tag'i tutmayan ya da tekrar gönderilen paket process()'e hiç ulaşmaz: alarm/özet yok."""
    async def s(edge, saat):
        sahte = paket({"t": 45, "h": 40}, 1, NOW, key=bytes(16))          # yanlış anahtar
        assert await core.ingest(sahte, "mqtt") == "bad_tag"
        iyi = paket({"t": 22, "h": 40}, 2, NOW)
        assert await core.ingest(iyi, "mqtt") == "ok"
        assert await core.ingest(iyi, "mqtt") == "replay"                 # aynı paket ikinci kez
        saat.t = NOW + 60
        await core.flush()
        return await edge.db.alerts(), await edge.db.aggregates()

    alarmlar, ozetler = calistir(tmp_path, s)
    assert alarmlar == []
    assert [(a.metric, a.count) for a in ozetler] == [("humidity", 1), ("temperature", 1)]


# --- dakika özeti: process() ve flush() --------------------------------------------------
def test_yeni_dakika_onceki_ozeti_kapatir(tmp_path):
    async def s(edge, saat):
        await core.ingest(paket({"t": 20, "h": 40}, 1, NOW + 10), "mqtt")
        await core.ingest(paket({"t": 22, "h": 40}, 2, NOW + 40), "mqtt")
        saat.t = NOW + 65
        await core.ingest(paket({"t": 24, "h": 40}, 3, NOW + 65), "mqtt")   # yeni dakika
        return await edge.db.aggregates("th01")

    ozetler = calistir(tmp_path, s)
    sicaklik = next(a for a in ozetler if a.metric == "temperature")
    assert (sicaklik.minute, sicaklik.avg, sicaklik.min, sicaklik.max, sicaklik.count) == (NOW, 21.0, 20, 22, 2)
    assert {a.minute for a in ozetler} == {NOW}       # yeni dakika henüz açık


def test_flush_susan_sensorun_dakikasini_kapatir(tmp_path):
    """Sensör susarsa dakika process() ile kapanmaz; periyodik flush() kapatır."""
    async def s(edge, saat):
        await core.ingest(paket({"t": 20, "h": 40}, 1, NOW + 10), "mqtt")
        saat.t = NOW + 30
        ayni_dakika = await core.flush()                 # dakika bitmedi: boş
        saat.t = NOW + 70
        ilk = await core.flush()
        ikinci = await core.flush()                      # ikinci kez aynı özet çıkmaz
        return ayni_dakika, ilk, ikinci, await edge.db.aggregates()

    ayni_dakika, ilk, ikinci, tablo = calistir(tmp_path, s)
    assert ayni_dakika == [] and ikinci == []
    assert [(a.metric, a.minute, a.count) for a in ilk] == [("humidity", NOW, 1), ("temperature", NOW, 1)]
    assert tablo == ilk


def test_periyodik_dongu_flush_cagirir(monkeypatch):
    """edge/main.py'deki döngü verilen adımı tekrar tekrar çağırır, hata olsa da durmaz."""
    cagri = []

    async def adim():
        cagri.append(1)
        if len(cagri) == 1:
            raise RuntimeError("deneme hatası")

    async def ana():
        gorev = asyncio.create_task(edge_main._periodic(0.01, adim))
        await asyncio.sleep(0.1)
        gorev.cancel()

    asyncio.run(ana())
    assert len(cagri) >= 3
    assert edge_main.FLUSH_SEC == 10


# --- uçtan uca: özet ve alarm outbox üzerinden buluta gider --------------------------------
def test_ozet_ve_alarm_buluta_ulasir(tmp_path):
    app = bulut_uygulamasi(tmp_path)
    transport = httpx.ASGITransport(app=app)
    saat = Saat()

    async def ana():
        edge = await core.init(str(tmp_path / "edge.db"), keys=KEYS, clock=saat)
        client = CloudClient("http://bulut", "edge-01", "edge-parola", transport=transport)
        uplink = Uplink(edge, client)
        await uplink.outbox.setup()
        try:
            await core.ingest(paket({"t": 22, "h": 40}, 1, NOW + 5), "mqtt")
            await core.ingest(paket({"t": 31, "h": 40}, 2, NOW + 15), "mqtt")    # temp_high
            saat.t = NOW + 70
            await core.flush()
            assert await uplink.sync_once() == 1
            async with httpx.AsyncClient(transport=transport, base_url="http://bulut") as panel:
                tok = (await panel.post("/auth/token",
                                        json={"username": "admin", "password": "panel-parola"})).json()
                panel.headers["Authorization"] = f"Bearer {tok['access_token']}"
                ozetler = (await panel.get("/aggregates", params={"device_id": "th01", "since": 0})).json()
                alarmlar = (await panel.get("/alerts")).json()
            return ozetler, alarmlar
        finally:
            await client.close()
            await core.close()

    ozetler, alarmlar = asyncio.run(ana())
    sicaklik = next(a for a in ozetler if a["metric"] == "temperature")
    assert (sicaklik["minute"], sicaklik["avg"], sicaklik["count"]) == (NOW, 26.5, 2)
    assert [(a["device_id"], a["rule"]) for a in alarmlar] == [("th01", "temp_high")]
