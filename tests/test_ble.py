"""BLE (#19): devices/ble_sensor.py ve edge/adapters/ble_adapter.py testleri.

edge/core.py (Gökçe, #6) hazır olmasa da çalışır: yoksa boş bir sahte modül konur,
`ingest` her testte monkeypatch ile verilir (CONTRACTS.md bölüm 9).
"""
import asyncio
import socket
import sys
import time
import types

import pytest

import edge
from common.crypto import envelope

try:
    from edge import core
except ImportError:                                  # edge/core.py henüz yok
    core = types.ModuleType("edge.core")
    sys.modules["edge.core"] = core
    edge.core = core

from devices.ble_sensor import DoorSensor, HeartBand, build_adv, run   # noqa: E402
from edge.adapters import ble_adapter                                  # noqa: E402
from edge.adapters.ble_adapter import parse_adv                        # noqa: E402

KEY = bytes(range(16))


def zarf(device_id="hr01", sayac=1, veri=None):
    return envelope.seal(KEY, device_id, sayac, veri or {"bpm": 72})


# --- yayın biçimi ----------------------------------------------------------------------
def test_build_adv_bicimi():
    z = zarf()
    adv = build_adv(z)
    assert adv[:3] == bytes([0x02, 0x01, 0x06])                 # Flags
    assert adv[3] == 3 + len(z)                                 # L = 3 + len(zarf)
    assert adv[4:7] == bytes([0xFF, 0xFF, 0xFF])                # tip 0xFF + şirket 0xFFFF (LE)
    assert adv[7:] == z
    assert len(adv) == 7 + len(z)


def test_parse_adv_geri_cevirir():
    z = zarf()
    assert parse_adv(build_adv(z)) == z
    h, veri = envelope.open(KEY, parse_adv(build_adv(z)))
    assert h.device_id == "hr01" and veri == {"bpm": 72}


def test_parse_adv_baska_yapilari_atlar():
    z = zarf()
    ad = bytes([0x02, 0x01, 0x06]) + bytes([0x05, 0x09]) + b"hr01" \
        + bytes([0x05, 0xFF, 0x4C, 0x00, 0x01, 0x02]) \
        + bytes([3 + len(z), 0xFF, 0xFF, 0xFF]) + z
    assert parse_adv(ad) == z                                   # isim ve Apple (0x004C) yapısı atlanır


@pytest.mark.parametrize("datagram", [
    b"",
    bytes([0x02, 0x01, 0x06]),                                   # yalnız Flags
    bytes([0x02, 0x01, 0x06, 0x00]) + b"\xff\xff\xff" + b"x" * 40,  # uzunluk 0: erken bitiş
    bytes([0x02, 0x01, 0x06, 0x50, 0xFF, 0xFF, 0xFF]) + b"x" * 10,  # yapı taşıyor
    bytes([0x02, 0x01, 0x06, 0x05, 0xFF, 0x4C, 0x00, 0x01, 0x02]),  # başka şirket
    bytes([0x02, 0x01, 0x06, 0x03, 0xFF, 0xFF, 0xFF]),          # şirket var ama zarf yok
    b"\x02\x01\x06" + b"\x80" * 300,                            # 255 bayttan büyük
    b"merhaba dunya",
])
def test_parse_adv_gecersiz(datagram):
    assert parse_adv(datagram) is None


def test_build_adv_cok_buyuk():
    with pytest.raises(ValueError):
        build_adv(b"x" * 300)


# --- simülatörler ----------------------------------------------------------------------
class Toplayici:
    def __init__(self):
        self.yayinlar: list[bytes] = []

    def __call__(self, data: bytes) -> None:
        self.yayinlar.append(data)

    def veriler(self, key=KEY):
        return [envelope.open(key, parse_adv(a)) for a in self.yayinlar]


def test_nabiz_her_yayin_gecerli_ve_sayac_artar():
    t = Toplayici()
    hb = HeartBand(KEY, t, seed=1)
    for i in range(20):
        assert hb.tick(i * 2.0)
    veriler = t.veriler()
    sayaclar = [h.counter for h, _ in veriler]
    assert sayaclar == sorted(sayaclar) and len(set(sayaclar)) == 20
    assert sayaclar[0] >= int(time.time() * 1000) - 60_000      # ms zamanından başlar
    assert all(h.device_id == "hr01" and 30 <= v["bpm"] <= 220 and isinstance(v["bpm"], int)
               for h, v in veriler)
    assert all(60 <= v["bpm"] <= 90 for _, v in veriler)


def test_nabiz_periyodu_2_sn():
    t = Toplayici()
    hb = HeartBand(KEY, t, seed=1)
    for i in range(10):                                         # 0, 0.5, ..., 4.5 sn
        hb.tick(i * 0.5)
    assert len(t.yayinlar) == 3                                 # 0, 2, 4. saniyeler


def test_nabiz_yuksek():
    t = Toplayici()
    hb = HeartBand(KEY, t, high=True, seed=1)
    hb.advertise()
    assert t.veriler()[0][1]["bpm"] > 120


def test_kapi_degisince_hemen_yayin():
    t = Toplayici()
    d = DoorSensor(KEY, t, change_prob=0, seed=1)
    d.tick(0.0)                                                 # ilk periyodik yayın
    d.tick(1.0)
    assert len(t.yayinlar) == 1
    assert d.set_door(1)                                        # açıldı -> hemen yayın
    assert not d.set_door(1)                                    # değişmedi -> yayın yok
    veriler = [v for _, v in t.veriler()]
    assert veriler[0]["o"] == 0 and veriler[1]["o"] == 1
    assert all(set(v) == {"o", "bat"} and 0 <= v["bat"] <= 100 for v in veriler)


def test_kapi_her_30_sn_ve_flip():
    t = Toplayici()
    d = DoorSensor(KEY, t, flip_every=10, seed=1)
    for s in range(0, 61):
        d.tick(float(s), 1.0)
    o = [v["o"] for _, v in t.veriler()]
    assert o[:2] == [0, 1]                                      # 0. sn periyodik, 10. sn açıldı
    assert len(t.yayinlar) == 7                                 # 0 + 10,20,...,60 sn değişimler
    d2 = DoorSensor(KEY, Toplayici(), change_prob=0)
    for s in range(0, 61):
        d2.tick(float(s), 1.0)
    assert len(d2.send.yayinlar) == 3                           # 0, 30, 60 sn


def test_kapi_pil_azalir():
    d = DoorSensor(KEY, Toplayici(), battery=87, change_prob=0)
    for s in range(1000):
        d.tick(float(s), 1.0)
    assert d.reading()["bat"] == 85


def test_run_count(monkeypatch):
    monkeypatch.setattr("devices.ble_sensor.time.sleep", lambda s: None)
    saat = iter(range(0, 10_000))
    monkeypatch.setattr("devices.ble_sensor.time.monotonic", lambda: float(next(saat)))
    t = Toplayici()
    run([HeartBand(KEY, t, seed=1), DoorSensor(KEY, t, change_prob=0, seed=1)], count=2)
    ids = [h.device_id for h, _ in t.veriler()]
    assert ids.count("hr01") >= 2 and ids.count("dr01") >= 2


# --- uçtan uca: gerçek UDP soketi -> adaptör -> sahte çekirdek ---------------------------
def test_udp_uctan_uca(monkeypatch):
    alinan: list[tuple[bytes, str, str]] = []

    async def sahte_ingest(packet, protocol, kind="telemetry"):
        alinan.append((packet, protocol, kind))
        try:
            envelope.open(KEY, packet)
        except envelope.EnvelopeError:
            return "bad_tag"
        return "ok"

    monkeypatch.setattr(core, "ingest", sahte_ingest, raising=False)

    async def senaryo():
        transport = await ble_adapter.start("127.0.0.1", 0)
        port = transport.get_extra_info("sockname")[1]
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            gonder = lambda data: sock.sendto(data, ("127.0.0.1", port)) and None   # noqa: E731
            hb = HeartBand(KEY, gonder, seed=1)
            d = DoorSensor(KEY, gonder, change_prob=0, seed=1)
            hb.advertise()
            d.advertise()
            sock.sendto(b"cop veri", ("127.0.0.1", port))                       # yok sayılır
            sock.sendto(build_adv(zarf()[:-1] + b"\x00"), ("127.0.0.1", port))  # tag bozuk
            for _ in range(100):
                if len(alinan) >= 3:
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)
        finally:
            sock.close()
            transport.close()

    asyncio.run(senaryo())
    assert len(alinan) == 3
    assert all(p == "ble" and k == "telemetry" for _, p, k in alinan)
    cihazlar = sorted(envelope.parse_header(pk).device_id for pk, _, _ in alinan)
    assert cihazlar == ["dr01", "hr01", "hr01"]


def test_cekirdek_hatasi_dinleyiciyi_dusurmez(monkeypatch):
    async def bozuk_ingest(packet, protocol, kind="telemetry"):
        raise RuntimeError("çekirdek hatası")

    monkeypatch.setattr(core, "ingest", bozuk_ingest, raising=False)
    proto = ble_adapter.BleProtocol()
    assert asyncio.run(proto._ingest(zarf(), ("127.0.0.1", 1))) is None
