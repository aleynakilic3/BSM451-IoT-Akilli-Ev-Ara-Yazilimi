"""BLE cihaz simülatörü (#19): kapı kontak sensörü (dr01) ve nabız bilekliği (hr01).

CONTRACTS.md bölüm 2, 3 ve 7. BLE yayını (advertisement) UDP ile taklit edilir:
datagram `BLE_UDP_HOST:BLE_UDP_PORT` adresine (varsayılan 255.255.255.255:47000, SO_BROADCAST) gider.

    02 01 06                      Flags (LE General Discoverable, BR/EDR yok)
    L  FF FF FF <zarf baytları>   Manufacturer Specific Data, şirket kimliği 0xFFFF, L = 3 + len(zarf)

Zarf en az 37 bayt olduğundan klasik BLE'nin 31 baytlık yayınına sığmaz; BLE 5 genişletilmiş
yayın (255 bayta kadar) varsayılır. BLE cihazları komut almaz, ACK göndermez.

- dr01: {"o": 0/1, "bat": %}  kapı değişince hemen + her 30 sn. Pil yavaşça azalır.
- hr01: {"bpm": n}            her 2 sn, 60–90 arası yavaş dalgalanır.

Çalıştırma (repo kökünden; Windows'ta tek makinede BLE_UDP_HOST=127.0.0.1 ya da --host 127.0.0.1):

    python -m devices.ble_sensor                      # iki cihaz birden, sürekli
    python -m devices.ble_sensor --device hr01 --count 5
    python -m devices.ble_sensor --device dr01 --flip 10   # kapı her 10 sn'de açılıp kapanır (demo)
    python -m devices.ble_sensor --open --high        # kapı açık başlar, nabız > 120 (alarm demosu)
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import random
import socket
import sys
import time
from typing import Callable

from common.crypto import envelope
from common.devices import BLE_COMPANY_ID, BLE_UDP_PORT, DEVICES, device_key

logger = logging.getLogger("iot.ble_sensor")

FLAGS_AD = bytes([0x02, 0x01, 0x06])
AD_TYPE_MANUFACTURER = 0xFF
MAX_ADV = 255
BLE_DEVICES = tuple(d for d, info in DEVICES.items() if info.protocol == "ble")   # ("dr01", "hr01")

Sender = Callable[[bytes], None]


def build_adv(packet: bytes) -> bytes:
    """Zarfı BLE yayın paketine sarar: Flags + Manufacturer Specific Data (şirket 0xFFFF)."""
    length = 3 + len(packet)                      # tip(1) + şirket(2) + zarf
    if length > 255 or len(FLAGS_AD) + 1 + length > MAX_ADV:
        raise ValueError(f"zarf çok büyük: {len(packet)} bayt")
    return FLAGS_AD + bytes([length, AD_TYPE_MANUFACTURER]) + BLE_COMPANY_ID.to_bytes(2, "little") + packet


class BleDevice:
    """Ortak kısım: sayaç, zarf ve yayın. Ağ kısmı `send` üzerinden; testte sahte verilebilir."""

    def __init__(self, device_id: str, key: bytes, send: Sender, *, seed: int | None = None) -> None:
        self.device_id = device_id
        self.key = key
        self.send = send
        self.rng = random.Random(seed)
        self.period = float(DEVICES[device_id].period_sec or 30)
        # ms zamanından başlar: yeniden başlayınca geri gitmez (bölüm 3).
        self.counter = int(time.time() * 1000)
        self.next_due = 0.0                       # time.monotonic() cinsinden

    def reading(self) -> dict[str, int | float]:
        raise NotImplementedError

    def advertise(self, payload: dict | None = None) -> bytes:
        payload = self.reading() if payload is None else payload
        packet = envelope.seal(self.key, self.device_id, self.counter, payload)
        self.counter += 1
        adv = build_adv(packet)
        try:
            self.send(adv)
        except OSError as exc:
            logger.warning("%s yayın gönderilemedi: %s", self.device_id, exc)
        else:
            logger.info("%s yayın sayaç=%d %d bayt veri=%s", self.device_id, self.counter - 1,
                        len(adv), json.dumps(payload))
        return adv

    def tick(self, now: float) -> bool:
        """Zamanı gelmişse yayın yapar. Yayın yaptıysa True."""
        if now >= self.next_due:
            self.advertise()
            self.next_due = now + self.period
            return True
        return False


class DoorSensor(BleDevice):
    """dr01: kapı değişince hemen ve her 30 sn'de yayın yapar."""

    def __init__(self, key: bytes, send: Sender, *, opened: bool = False, battery: float = 87.0,
                 flip_every: float = 0.0, change_prob: float = 0.01, seed: int | None = None) -> None:
        super().__init__("dr01", key, send, seed=seed)
        self.opened = 1 if opened else 0
        self.battery = battery
        self.flip_every = flip_every              # >0: kapı bu kadar sn'de bir değişir (demo)
        self.change_prob = change_prob            # flip_every yoksa saniye başına değişme olasılığı
        self._last_flip: float | None = None

    def reading(self) -> dict[str, int]:
        return {"o": self.opened, "bat": max(0, min(100, round(self.battery)))}

    def set_door(self, opened: int) -> bool:
        """Kapı durumunu değiştirir; değiştiyse hemen yayın yapar."""
        opened = 1 if opened else 0
        if opened == self.opened:
            return False
        self.opened = opened
        logger.info("dr01 kapı %s", "AÇILDI" if opened else "kapandı")
        self.advertise()
        return True

    def tick(self, now: float, dt: float = 1.0) -> bool:
        self.battery = max(0.0, self.battery - dt * 0.002)        # ~1 % / 8 dk, demo için hızlı
        changed = False
        if self.flip_every > 0:
            if self._last_flip is None:
                self._last_flip = now
            elif now - self._last_flip >= self.flip_every:
                self._last_flip = now
                changed = self.set_door(1 - self.opened)
        elif self.rng.random() < self.change_prob * dt:
            changed = self.set_door(1 - self.opened)
        if changed:
            self.next_due = now + self.period    # değişim yayını periyodik sayacı sıfırlar
            return True
        return super().tick(now)


class HeartBand(BleDevice):
    """hr01: her 2 sn'de nabız. high=True ise 125–140 (hr_high alarmı demosu)."""

    def __init__(self, key: bytes, send: Sender, *, high: bool = False, seed: int | None = None) -> None:
        super().__init__("hr01", key, send, seed=seed)
        self.high = high
        self.base = 72.0

    def reading(self) -> dict[str, int]:
        if self.high:
            bpm = self.rng.uniform(125, 140)
        else:
            self.base += self.rng.gauss(0, 1.0)
            self.base = min(88.0, max(62.0, self.base))
            bpm = self.base + 2 * math.sin(time.time() / 20)
        return {"bpm": int(round(min(220, max(30, bpm))))}


def udp_sender(host: str, port: int) -> tuple[Sender, socket.socket]:
    """SO_BROADCAST açık bir UDP soketiyle gönderen fonksiyon."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    return (lambda data: sock.sendto(data, (host, port)) and None), sock


def run(devices: list[BleDevice], count: int = 0, step: float = 0.5) -> None:
    """Cihazları çalıştırır. count > 0 ise her cihaz en az count yayın yapınca durur."""
    sent = {d.device_id: 0 for d in devices}
    last = time.monotonic()
    while True:
        now = time.monotonic()
        dt, last = now - last, now
        for d in devices:
            before = d.counter
            if isinstance(d, DoorSensor):
                d.tick(now, dt)
            else:
                d.tick(now)
            sent[d.device_id] += d.counter - before
        if count and all(n >= count for n in sent.values()):
            return
        time.sleep(step)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BLE (UDP yayın) simülatörü: dr01 kapı, hr01 nabız")
    parser.add_argument("--device", choices=[*BLE_DEVICES, "all"], default="all")
    parser.add_argument("--host", default=os.getenv("BLE_UDP_HOST", "255.255.255.255"),
                        help="hedef adres (varsayılan BLE_UDP_HOST; Windows'ta tek makinede 127.0.0.1)")
    parser.add_argument("--port", type=int, default=int(os.getenv("BLE_UDP_PORT", BLE_UDP_PORT)))
    parser.add_argument("--count", type=int, default=0, help="cihaz başına yayın sayısı (0: sürekli)")
    parser.add_argument("--open", action="store_true", help="kapı açık başlar")
    parser.add_argument("--flip", type=float, default=0.0, help="kapı her FLIP sn'de değişir (0: rastgele)")
    parser.add_argument("--high", action="store_true", help="nabız 125–140 (hr_high alarmı)")
    parser.add_argument("--seed", type=int, help="tekrarlanabilir veri için tohum")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.count < 0 or args.flip < 0 or not 0 < args.port < 65536:
        parser.error("count ≥ 0, flip ≥ 0 ve 0 < port < 65536 olmalı")
    ids = BLE_DEVICES if args.device == "all" else (args.device,)
    try:
        keys = {d: device_key(d) for d in ids}
    except (KeyError, ValueError) as exc:
        logger.error("%s", exc)
        return 1
    send, sock = udp_sender(args.host, args.port)
    devices: list[BleDevice] = []
    if "dr01" in ids:
        devices.append(DoorSensor(keys["dr01"], send, opened=args.open, flip_every=args.flip, seed=args.seed))
    if "hr01" in ids:
        devices.append(HeartBand(keys["hr01"], send, high=args.high, seed=args.seed))
    logger.info("BLE simülatörü başladı: %s -> udp://%s:%d", ", ".join(ids), args.host, args.port)
    try:
        run(devices, args.count)
    except KeyboardInterrupt:
        logger.info("durduruldu")
    finally:
        sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
