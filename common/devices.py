"""Cihaz kayıt defteri: hangi cihaz var, ne gönderir, hangi komutu alır.

CONTRACTS.md'deki tabloların kod hâli. Simülatörler (devices/), edge ve
bulut API'si cihaz bilgisini buradan okur; elle kopyalamayın.

Anahtar üretmek için (çıktıyı .env dosyasına yapıştırın):

    python -m common.devices
"""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()   # .env dosyasını (varsa) ortam değişkenlerine yükler

# Komut yönünde (edge -> cihaz) sayaç bu değerden başlar (en üst bit 1).
# Böylece cihazın kendi sayacıyla aynı nonce hiçbir zaman oluşmaz.
CMD_COUNTER_BASE = 2**63

REPLAY_WINDOW_SEC = 60      # |şimdi - zaman| bundan büyükse paket reddedilir
BLE_UDP_PORT = 47000
BLE_COMPANY_ID = 0xFFFF     # "test" üretici kimliği (Bluetooth SIG'de ayrılmış)


@dataclass(frozen=True)
class Metric:
    key: str            # zarftaki kısa anahtar, ör. "t"
    name: str           # readings.metric sütunundaki ad, ör. "temperature"
    unit: str
    min: float          # geçerli aralık; dışındaki değer "out_of_range" işaretlenir
    max: float
    deadband: float     # son kaydedilenden bu kadar az değişen değer atılır (0: aynısı atılır)
    zscore: bool        # anomali (z-skoru) kontrolü yapılır mı


METRICS: dict[str, Metric] = {m.key: m for m in [
    Metric("t",   "temperature", "°C",  -40, 85,   0.1, True),
    Metric("h",   "humidity",    "%",     0, 100,  1.0, True),
    Metric("m",   "motion",      "",      0, 1,    0,   False),
    Metric("on",  "state",       "",      0, 1,    0,   False),
    Metric("b",   "brightness",  "%",     0, 100,  0,   False),
    Metric("p",   "power",       "W",     0, 3500, 1.0, True),
    Metric("o",   "door",        "",      0, 1,    0,   False),
    Metric("bat", "battery",     "%",     0, 100,  1.0, False),
    Metric("bpm", "heart_rate",  "bpm",  30, 220,  1.0, True),
]}


@dataclass(frozen=True)
class CommandSpec:
    name: str           # zarftaki "c" alanı
    min: int            # "v" alanının geçerli aralığı
    max: int


@dataclass(frozen=True)
class DeviceInfo:
    id: str             # 4 ASCII karakter (zarfa ve MQTT topic'ine girer)
    name: str
    room: str
    protocol: str       # "mqtt" | "http" | "ble"
    keys: tuple[str, ...]           # telemetri payload'ındaki kısa anahtarlar
    period_sec: int | None          # None: yalnızca olay olunca gönderir
    commands: tuple[CommandSpec, ...] = ()


DEVICES: dict[str, DeviceInfo] = {d.id: d for d in [
    DeviceInfo("th01", "Sıcaklık/nem sensörü", "salon", "mqtt", ("t", "h"), 5,
               (CommandSpec("period", 1, 3600),)),
    DeviceInfo("mo01", "Hareket sensörü", "koridor", "mqtt", ("m",), None,
               (CommandSpec("enable", 0, 1),)),
    DeviceInfo("lb01", "Akıllı ampul", "salon", "mqtt", ("on", "b"), None,
               (CommandSpec("power", 0, 1), CommandSpec("brightness", 0, 100))),
    DeviceInfo("pl01", "Akıllı priz", "mutfak", "http", ("on", "p"), 10,
               (CommandSpec("power", 0, 1),)),
    DeviceInfo("dr01", "Kapı kontak sensörü", "giris", "ble", ("o", "bat"), 30),
    DeviceInfo("hr01", "Nabız bilekliği", "yatak", "ble", ("bpm",), 2),
]}


def topic(device_id: str, channel: str) -> str:
    """MQTT topic'i: ev/<oda>/<cihaz_id>/<kanal>. kanal: telemetry|status|cmd|ack"""
    return f"ev/{DEVICES[device_id].room}/{device_id}/{channel}"


def device_key(device_id: str) -> bytes:
    """Cihazın 16 baytlık anahtarı, .env'deki KEY_<ID> satırından (32 hex karakter)."""
    name = f"KEY_{device_id.upper()}"
    value = os.environ.get(name)
    if not value:
        raise KeyError(f"{name} tanımlı değil: 'python -m common.devices' çıktısını .env'ye ekleyin")
    key = bytes.fromhex(value)
    if len(key) != 16:
        raise ValueError(f"{name} 32 hex karakter (16 bayt) olmalı")
    return key


if __name__ == "__main__":
    print("# Cihaz anahtarları (provisioning). .env dosyasına yapıştırın, Git'e koymayın.")
    for dev_id in DEVICES:
        print(f"KEY_{dev_id.upper()}={secrets.token_hex(16)}")
