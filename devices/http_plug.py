"""Akıllı priz (pl01) simülatörü: telemetriyi HTTP ile edge'e gönderir, komutları HTTP ile sorar (#11).

CONTRACTS.md bölüm 3, 6 ve 8.

- Her 10 sn'de `POST /ingest/http` ile {"on": 0/1, "p": watt} telemetrisi (şifreli zarf, ham bayt).
- Her 2 sn'de `GET /cmd/pl01` ile komut sorar. Komut gelirse doğrular (tag, cihaz, sayaç ≥ 2^63,
  sayaç > son kabul, |şimdi - zaman| ≤ 60 sn), uygular, `POST /ack/http` ile ACK yollar ve yeni durumu
  hemen telemetri olarak gönderir. Doğrulanamayan komutu yok sayar, ACK göndermez.

Çalıştırma (repo kökünden):

    python -m devices.http_plug                 # sürekli
    python -m devices.http_plug --count 3       # 3 telemetri gönderip çık
    python -m devices.http_plug --load 2000     # su ısıtıcısı gibi yüksek tüketim
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import random
import sys
import time

import httpx

from common.crypto import envelope
from common.devices import CMD_COUNTER_BASE, DEVICES, REPLAY_WINDOW_SEC, device_key

logger = logging.getLogger("iot.http_plug")

DEVICE_ID = "pl01"
OCTET = {"Content-Type": "application/octet-stream"}
TELEMETRY_PERIOD = float(DEVICES[DEVICE_ID].period_sec or 10)   # 10 sn
POLL_PERIOD = 2.0
HTTP_TIMEOUT = 5.0


class HttpPlug:
    """Prizin durumu ve edge ile konuşması. Ağ kısmı `client` üzerinden; testte sahte istemci verilebilir."""

    def __init__(self, key: bytes, client: httpx.Client, *, load: float = 84.5,
                 seed: int | None = None, device_id: str = DEVICE_ID) -> None:
        self.key = key
        self.client = client
        self.device_id = device_id
        self.load = load
        self.on = 1
        self.rng = random.Random(seed)
        # Telemetri ve ACK aynı sayacı paylaşır; ms zamanından başlar (yeniden başlayınca geri gitmez).
        self.counter = int(time.time() * 1000)
        self.last_cmd_counter = CMD_COUNTER_BASE - 1   # komutlarda son kabul edilen sayaç
        self.commands = {c.name: c for c in DEVICES[device_id].commands}

    # --- telemetri -------------------------------------------------------------------
    def reading(self) -> dict[str, float | int]:
        """Açıkken yük etrafında dalgalanan güç (W), kapalıyken 0."""
        if not self.on:
            return {"on": 0, "p": 0.0}
        wave = 0.04 * self.load * math.sin(time.time() / 60)       # yavaş değişim
        noise = self.rng.gauss(0, 0.01 * self.load)
        p = min(3500.0, max(0.0, self.load + wave + noise))
        return {"on": 1, "p": round(p, 1)}

    def _seal(self, payload: dict) -> bytes:
        packet = envelope.seal(self.key, self.device_id, self.counter, payload)
        self.counter += 1
        return packet

    def _post(self, path: str, payload: dict) -> int | None:
        packet = self._seal(payload)
        try:
            r = self.client.post(path, content=packet, headers=OCTET)
        except httpx.HTTPError as exc:
            logger.warning("%s gönderilemedi: %s", path, exc)
            return None
        if r.status_code == 204:
            logger.info("%s sayaç=%d veri=%s", path, self.counter - 1, json.dumps(payload))
        else:
            logger.warning("%s reddedildi: HTTP %d veri=%s", path, r.status_code, json.dumps(payload))
        return r.status_code

    def send_telemetry(self) -> int | None:
        return self._post("/ingest/http", self.reading())

    def send_ack(self, cmd_id: object, ok: bool, err: str | None = None) -> int | None:
        body: dict = {"id": cmd_id, "ok": ok}
        if err:
            body["err"] = err
        return self._post("/ack/http", body)

    # --- komutlar --------------------------------------------------------------------
    def poll_command(self) -> bool:
        """`GET /cmd/pl01`; komut geldiyse işler. Komut işlendiyse True."""
        try:
            r = self.client.get(f"/cmd/{self.device_id}")
        except httpx.HTTPError as exc:
            logger.warning("komut sorulamadı: %s", exc)
            return False
        if r.status_code == 204:
            return False
        if r.status_code != 200:
            logger.warning("komut sorgusu: beklenmeyen HTTP %d", r.status_code)
            return False
        return self.handle_command(r.content)

    def verify_command(self, packet: bytes, now: int | None = None) -> dict | None:
        """Bölüm 3'teki kabul kuralları. Geçerse komut sözlüğü, geçmezse None (ekrana yazar)."""
        now = int(time.time()) if now is None else now
        try:
            header, cmd = envelope.open(self.key, packet)
        except envelope.EnvelopeAuthError:
            logger.warning("komut yok sayıldı: bad_tag")
            return None
        except envelope.EnvelopeError as exc:
            logger.warning("komut yok sayıldı: bad_format (%s)", exc)
            return None
        if header.device_id != self.device_id:
            logger.warning("komut yok sayıldı: başka cihaza ait (%s)", header.device_id)
            return None
        if header.counter < CMD_COUNTER_BASE or header.counter <= self.last_cmd_counter \
                or abs(now - header.timestamp) > REPLAY_WINDOW_SEC:
            logger.warning("komut yok sayıldı: replay (sayaç=%d, zaman=%d)", header.counter, header.timestamp)
            return None
        if not isinstance(cmd, dict):
            logger.warning("komut yok sayıldı: bad_format (JSON nesne değil)")
            return None
        self.last_cmd_counter = header.counter
        return cmd

    def handle_command(self, packet: bytes, now: int | None = None) -> bool:
        cmd = self.verify_command(packet, now)
        if cmd is None:
            return False
        cmd_id, name, value = cmd.get("id"), cmd.get("c"), cmd.get("v")
        spec = self.commands.get(name)
        if spec is None:
            logger.warning("komut %s: bilinmeyen komut %r", cmd_id, name)
            self.send_ack(cmd_id, False, "bilinmeyen komut")
            return True
        if isinstance(value, bool) or not isinstance(value, int) or not spec.min <= value <= spec.max:
            logger.warning("komut %s: geçersiz değer %s=%r", cmd_id, name, value)
            self.send_ack(cmd_id, False, "geçersiz değer")
            return True
        if name == "power":
            self.on = value
        logger.info("komut %s uygulandı: %s=%d", cmd_id, name, value)
        self.send_ack(cmd_id, True)
        self.send_telemetry()          # yeni durum hemen
        return True

    # --- döngü -----------------------------------------------------------------------
    def run(self, count: int = 0, telemetry_period: float = TELEMETRY_PERIOD,
            poll_period: float = POLL_PERIOD) -> None:
        """count telemetri gönderince durur (0: sürekli). Arada her poll_period'da komut sorar."""
        sent = 0
        next_tel = time.monotonic()
        next_poll = time.monotonic()
        while count == 0 or sent < count:
            now = time.monotonic()
            if now >= next_tel:
                self.send_telemetry()
                sent += 1
                next_tel += telemetry_period
            if now >= next_poll:
                self.poll_command()
                next_poll += poll_period
            if count and sent >= count:
                break
            time.sleep(max(0.0, min(next_tel, next_poll) - time.monotonic()))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Akıllı priz (pl01) HTTP simülatörü")
    parser.add_argument("--url", default=os.getenv("EDGE_HTTP_URL", "http://localhost:8001"),
                        help="edge HTTP adresi (varsayılan EDGE_HTTP_URL)")
    parser.add_argument("--count", type=int, default=0, help="telemetri sayısı (0: sürekli)")
    parser.add_argument("--interval", type=float, default=TELEMETRY_PERIOD, help="telemetri aralığı, sn")
    parser.add_argument("--poll", type=float, default=POLL_PERIOD, help="komut sorma aralığı, sn")
    parser.add_argument("--load", type=float, default=84.5, help="açıkken ortalama güç, W (0..3500)")
    parser.add_argument("--off", action="store_true", help="priz kapalı başlar")
    parser.add_argument("--seed", type=int, help="tekrarlanabilir gürültü için tohum")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)      # her isteği ayrıca yazmasın
    if args.count < 0 or args.interval <= 0 or args.poll <= 0 or not 0 <= args.load <= 3500:
        parser.error("count ≥ 0, interval/poll > 0 ve 0 ≤ load ≤ 3500 olmalı")
    try:
        key = device_key(DEVICE_ID)
    except (KeyError, ValueError) as exc:
        logger.error("%s", exc)
        return 1
    with httpx.Client(base_url=args.url, timeout=HTTP_TIMEOUT) as client:
        plug = HttpPlug(key, client, load=args.load, seed=args.seed)
        plug.on = 0 if args.off else 1
        logger.info("pl01 başladı: edge=%s", args.url)
        try:
            plug.run(args.count, args.interval, args.poll)
        except KeyboardInterrupt:
            logger.info("durduruldu")
    return 0


if __name__ == "__main__":
    sys.exit(main())
