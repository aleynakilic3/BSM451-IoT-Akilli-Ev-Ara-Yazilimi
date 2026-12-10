"""HTTP priz (#11): edge/adapters/http_adapter.py ve devices/http_plug.py testleri.

edge/core.py (Gökçe, #6) hazır olmasa da çalışır: yoksa boş bir sahte modül konur,
fonksiyonları her testte monkeypatch ile verilir (CONTRACTS.md bölüm 9).
"""
import sys
import time
import types

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import edge
from common.crypto import envelope
from common.devices import CMD_COUNTER_BASE, REPLAY_WINDOW_SEC

try:
    from edge import core
except ImportError:                                  # edge/core.py henüz yok
    core = types.ModuleType("edge.core")
    sys.modules["edge.core"] = core
    edge.core = core

from devices.http_plug import HttpPlug               # noqa: E402
from edge.adapters import http_adapter               # noqa: E402

KEY = bytes(range(16))
OCT = {"Content-Type": "application/octet-stream"}


class SahteEdge:
    """Bölüm 3 kurallarını uygulayan küçük bir edge çekirdeği taklidi + komut kuyruğu."""

    def __init__(self):
        self.son_sayac: dict[str, int] = {}
        self.alinan: list[tuple[str, dict]] = []      # (kind, payload)
        self.kuyruk: list[bytes] = []
        self.cmd_sayac = CMD_COUNTER_BASE + int(time.time() * 1000)

    async def ingest(self, packet, protocol, kind="telemetry"):
        assert protocol == "http"
        try:
            h = envelope.parse_header(packet)
        except envelope.EnvelopeFormatError:
            return "bad_format"
        if h.device_id != "pl01":
            return "unknown_device"
        try:
            h, veri = envelope.open(KEY, packet)
        except envelope.EnvelopeAuthError:
            return "bad_tag"
        except envelope.EnvelopeFormatError:
            return "bad_format"
        if h.counter <= self.son_sayac.get(h.device_id, -1) or abs(time.time() - h.timestamp) > 60:
            return "replay"
        self.son_sayac[h.device_id] = h.counter
        self.alinan.append((kind, veri))
        return "ok"

    async def next_command(self, device_id):
        return self.kuyruk.pop(0) if device_id == "pl01" and self.kuyruk else None

    def komut(self, cmd: dict, sayac: int | None = None, zaman: int | None = None, key: bytes = KEY) -> bytes:
        if sayac is None:
            self.cmd_sayac += 1
            sayac = self.cmd_sayac
        paket = envelope.seal(key, "pl01", sayac, cmd, timestamp=zaman)
        self.kuyruk.append(paket)
        return paket


@pytest.fixture
def sahte(monkeypatch):
    s = SahteEdge()
    monkeypatch.setattr(core, "ingest", s.ingest, raising=False)
    monkeypatch.setattr(core, "next_command", s.next_command, raising=False)
    return s


@pytest.fixture
def client(sahte):
    app = FastAPI()
    app.include_router(http_adapter.router)
    with TestClient(app) as c:
        yield c


@pytest.fixture
def priz(client):
    return HttpPlug(KEY, client, seed=1)


# --- Adaptör: sözleşmedeki HTTP kodları -----------------------------------------------
def test_gecerli_telemetri_204(client, sahte):
    paket = envelope.seal(KEY, "pl01", 1, {"on": 1, "p": 84.5})
    assert client.post("/ingest/http", content=paket, headers=OCT).status_code == 204
    assert sahte.alinan == [("telemetry", {"on": 1, "p": 84.5})]


def test_replay_409(client):
    paket = envelope.seal(KEY, "pl01", 5, {"on": 1, "p": 80})
    assert client.post("/ingest/http", content=paket, headers=OCT).status_code == 204
    assert client.post("/ingest/http", content=paket, headers=OCT).status_code == 409


def test_eski_paket_409(client):
    paket = envelope.seal(KEY, "pl01", 7, {"on": 1, "p": 80}, timestamp=int(time.time()) - 120)
    assert client.post("/ingest/http", content=paket, headers=OCT).status_code == 409


def test_tamper_401(client):
    paket = bytearray(envelope.seal(KEY, "pl01", 9, {"on": 1, "p": 80}))
    paket[30] ^= 1
    assert client.post("/ingest/http", content=bytes(paket), headers=OCT).status_code == 401


def test_sahte_cihaz_404(client):
    paket = envelope.seal(KEY, "zz99", 1, {"on": 1, "p": 80})
    assert client.post("/ingest/http", content=paket, headers=OCT).status_code == 404


def test_bozuk_paket_400(client):
    assert client.post("/ingest/http", content=b"0123456789", headers=OCT).status_code == 400


def test_buyuk_govde_413(client, sahte):
    assert client.post("/ingest/http", content=b"x" * 1025, headers=OCT).status_code == 413
    assert sahte.alinan == []


def test_1024_bayt_sinira_takilmaz(client):
    # Tam 1024 bayt kabul edilir (çekirdeğe gider; bozuk olduğu için 400 döner, 413 değil)
    assert client.post("/ingest/http", content=b"x" * 1024, headers=OCT).status_code == 400


def test_ack_ucu_kind_ack(client, sahte):
    paket = envelope.seal(KEY, "pl01", 11, {"id": 3, "ok": True})
    assert client.post("/ack/http", content=paket, headers=OCT).status_code == 204
    assert sahte.alinan == [("ack", {"id": 3, "ok": True})]


def test_cmd_bos_204(client):
    assert client.get("/cmd/pl01").status_code == 204


def test_cmd_her_cagrida_bir_komut(client, sahte):
    p1 = sahte.komut({"id": 1, "c": "power", "v": 0})
    p2 = sahte.komut({"id": 2, "c": "power", "v": 1})
    r = client.get("/cmd/pl01")
    assert r.status_code == 200 and r.content == p1
    assert r.headers["content-type"] == "application/octet-stream"
    assert client.get("/cmd/pl01").content == p2
    assert client.get("/cmd/pl01").status_code == 204


# --- Simülatör ----------------------------------------------------------------------
def test_telemetri_bicimi(priz, sahte):
    assert priz.send_telemetry() == 204
    kind, veri = sahte.alinan[0]
    assert kind == "telemetry" and set(veri) == {"on", "p"}
    assert veri["on"] == 1 and 0 < veri["p"] <= 3500


def test_sayac_artar_telemetri_ve_ack_ortak(priz):
    bas = priz.counter
    priz.send_telemetry()
    priz.send_ack(1, True)
    priz.send_telemetry()
    assert priz.counter == bas + 3


def test_kapatma_komutu(priz, sahte):
    sahte.komut({"id": 17, "c": "power", "v": 0})
    assert priz.poll_command() is True
    assert priz.on == 0
    # önce ACK, hemen ardından yeni durum
    assert sahte.alinan == [("ack", {"id": 17, "ok": True}), ("telemetry", {"on": 0, "p": 0.0})]


def test_gecersiz_deger_ok_false(priz, sahte):
    sahte.komut({"id": 4, "c": "power", "v": 5})
    priz.poll_command()
    assert priz.on == 1
    assert sahte.alinan == [("ack", {"id": 4, "ok": False, "err": "geçersiz değer"})]


def test_baska_cihazin_komutu_ok_false(priz, sahte):
    sahte.komut({"id": 5, "c": "brightness", "v": 50})
    priz.poll_command()
    assert sahte.alinan[0][1]["ok"] is False


def test_komut_yoksa_hicbir_sey_olmaz(priz, sahte):
    assert priz.poll_command() is False
    assert sahte.alinan == []


@pytest.mark.parametrize("bozma", ["yanlis_anahtar", "dusuk_sayac", "eski", "tamper"])
def test_dogrulanamayan_komut_yok_sayilir(priz, sahte, bozma):
    cmd = {"id": 9, "c": "power", "v": 0}
    if bozma == "yanlis_anahtar":
        sahte.komut(cmd, key=bytes(16))
    elif bozma == "dusuk_sayac":                       # cihaz yönü sayacı (üst bit 0)
        sahte.komut(cmd, sayac=int(time.time() * 1000))
    elif bozma == "eski":
        sahte.komut(cmd, zaman=int(time.time()) - REPLAY_WINDOW_SEC - 5)
    else:
        p = bytearray(sahte.komut(cmd))
        p[25] ^= 1
        sahte.kuyruk[-1] = bytes(p)
    assert priz.poll_command() is False
    assert priz.on == 1 and sahte.alinan == []        # uygulanmadı, ACK yok


def test_ayni_komut_iki_kez_gelirse_ikincisi_yok_sayilir(priz, sahte):
    paket = sahte.komut({"id": 1, "c": "power", "v": 0})
    priz.poll_command()
    sahte.kuyruk.append(paket)
    assert priz.poll_command() is False
    assert [k for k, _ in sahte.alinan] == ["ack", "telemetry"]


def test_run_count_ile_durur(priz, sahte):
    priz.run(count=3, telemetry_period=0.01, poll_period=0.005)
    assert [k for k, _ in sahte.alinan] == ["telemetry"] * 3


def test_kapali_priz_sifir_watt():
    p = HttpPlug(KEY, client=None, seed=1)
    p.on = 0
    assert p.reading() == {"on": 0, "p": 0.0}
