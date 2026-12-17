"""MQTT simülatörü (#5) komut + ACK testleri. Broker gerekmez: yayınlar bir listeye yazılır."""
import time

import pytest

from common.crypto import envelope
from common.devices import CMD_COUNTER_BASE, topic
from devices.mqtt_simulator import MqttDevice

KEY = bytes(range(16))


def make(device_id: str):
    sent: list[tuple[str, bytes]] = []
    dev = MqttDevice(device_id, KEY, lambda t, data: sent.append((t, data)), seed=1)
    return dev, sent


def cmd(device_id: str, body: dict, counter: int = CMD_COUNTER_BASE + 1, ts: int | None = None,
        key: bytes = KEY) -> bytes:
    return envelope.seal(key, device_id, counter, body, timestamp=ts)


def opened(sent, channel):
    return [envelope.open(KEY, data)[1] for t, data in sent if t.endswith("/" + channel)]


def test_lb01_power_komutu_uygulanir_ack_ve_telemetri_gider():
    dev, sent = make("lb01")
    assert dev.handle_command(cmd("lb01", {"id": 7, "c": "power", "v": 0}))
    assert dev.on == 0
    assert sent[0][0] == topic("lb01", "ack")
    assert opened(sent, "ack") == [{"id": 7, "ok": True}]
    assert opened(sent, "telemetry") == [{"on": 0, "b": 70}]


def test_ack_ve_telemetri_ayni_artan_sayaci_kullanir():
    dev, sent = make("lb01")
    dev.handle_command(cmd("lb01", {"id": 1, "c": "brightness", "v": 30}))
    counters = [envelope.parse_header(d).counter for _, d in sent]
    assert counters == sorted(counters) and len(set(counters)) == len(counters)
    assert all(c < CMD_COUNTER_BASE for c in counters)


def test_th01_period_komutu():
    dev, _ = make("th01")
    dev.handle_command(cmd("th01", {"id": 2, "c": "period", "v": 2}))
    assert dev.period == 2.0


def test_mo01_enable_0_hareketi_susturur():
    dev, sent = make("mo01")
    dev.motion = 1
    dev.handle_command(cmd("mo01", {"id": 3, "c": "enable", "v": 0}))
    assert dev.enable == 0 and dev.reading() == {"m": 0}
    assert not dev.step_motion()


@pytest.mark.parametrize("body,err", [
    ({"id": 4, "c": "period", "v": 1}, "bilinmeyen komut"),        # lb01'in komutu değil
    ({"id": 4, "c": "brightness", "v": 101}, "geçersiz değer"),
    ({"id": 4, "c": "power", "v": True}, "geçersiz değer"),
])
def test_gecersiz_komut_ok_false_ack(body, err):
    dev, sent = make("lb01")
    assert dev.handle_command(cmd("lb01", body))
    assert opened(sent, "ack") == [{"id": 4, "ok": False, "err": err}]
    assert opened(sent, "telemetry") == []


@pytest.mark.parametrize("packet", [
    cmd("lb01", {"id": 5, "c": "power", "v": 0}, key=bytes(16)),            # yanlış anahtar
    cmd("lb01", {"id": 5, "c": "power", "v": 0}, counter=123),              # cihaz yönü sayacı
    cmd("lb01", {"id": 5, "c": "power", "v": 0}, ts=int(time.time()) - 120),  # eski
    cmd("th01", {"id": 5, "c": "power", "v": 0}),                           # başka cihaz
    b"\x01bozuk",
])
def test_dogrulanamayan_komut_yok_sayilir_ack_yok(packet):
    dev, sent = make("lb01")
    assert not dev.handle_command(packet)
    assert sent == [] and dev.on == 1


def test_ayni_komut_iki_kez_gelirse_ikincisi_replay():
    dev, sent = make("lb01")
    p = cmd("lb01", {"id": 6, "c": "power", "v": 0})
    assert dev.handle_command(p)
    n = len(sent)
    assert not dev.handle_command(p)
    assert len(sent) == n
