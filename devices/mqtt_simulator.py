"""MQTT cihaz simülatörleri (#5): th01, mo01, lb01. CONTRACTS.md bölüm 2, 3, 5 ve 8.

Her cihaz:
- şifreli telemetriyi (Ascon zarfı) `ev/<oda>/<id>/telemetry` topic'ine yayınlar,
- `ev/<oda>/<id>/status` topic'ine `online` / `offline` yazar (Last Will ile),
- `ev/<oda>/<id>/cmd` topic'ine abone olur; gelen komutu doğrular (tag, cihaz, sayaç ≥ 2^63,
  sayaç > son kabul, |şimdi - zaman| ≤ 60 sn), uygular, `ack` topic'ine ACK yollar ve yeni durumu
  hemen telemetri olarak gönderir. Doğrulanamayan komut yok sayılır, ACK gönderilmez.

| Cihaz | Durum                      | Ne zaman gönderir                       | Komut               |
|-------|----------------------------|-----------------------------------------|---------------------|
| th01  | sıcaklık, nem              | her `period` sn (vars. 5)               | period 1..3600      |
| mo01  | hareket 0/1, etkin mi      | hareket değişince + her 60 sn           | enable 0/1          |
| lb01  | açık/kapalı, parlaklık     | durum değişince (komutla) + her 60 sn   | power 0/1, brightness 0..100 |

Çalıştırma (repo kökünden):

    python -m devices.mqtt_simulator                       # üç cihaz birlikte, sürekli
    python -m devices.mqtt_simulator --device th01 --hot   # sıcaklık > 30 °C (temp_high alarmı)
    python -m devices.mqtt_simulator --interval 2          # hepsi 2 sn'de bir (demo için hızlı)
    python -m devices.mqtt_simulator --device th01 --count 5 --plaintext   # yalnızca ACL duman denemesi
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import random
import sys
import threading
import time

import paho.mqtt.client as mqtt

from common.crypto import envelope
from common.devices import CMD_COUNTER_BASE, DEVICES, REPLAY_WINDOW_SEC, device_key, topic

logger = logging.getLogger("iot.mqtt_simulator")

MQTT_DEVICES = [d.id for d in DEVICES.values() if d.protocol == "mqtt"]     # th01, mo01, lb01
HEARTBEAT_SEC = 60.0          # olayla gönderen cihazlar (mo01, lb01) en az bu sıklıkla gönderir


class MqttDevice:
    """Bir MQTT cihazının durumu, telemetrisi ve komut işleme mantığı.

    Ağ kısmı `publish(topic, bytes)` çağrısıyla dışarı verilir; testte sahte bir fonksiyon verilebilir.
    paho komutları kendi iş parçacığında teslim ettiği için sayaç bir kilitle korunur.
    """

    def __init__(self, device_id: str, key: bytes | None, publish, *, seed: int | None = None,
                 hot: bool = False, period: float | None = None) -> None:
        if device_id not in MQTT_DEVICES:
            raise ValueError(f"bilinmeyen MQTT cihazı: {device_id}; seçenekler: {', '.join(MQTT_DEVICES)}")
        self.device_id = device_id
        self.key = key                          # None: şifresiz (yalnızca --plaintext duman denemesi)
        self.publish = publish
        self.rng = random.Random(seed)
        self.hot = hot
        self.commands = {c.name: c for c in DEVICES[device_id].commands}
        # Telemetri ve ACK aynı sayacı paylaşır; ms zamanından başlar (yeniden başlayınca geri gitmez).
        self.counter = int(time.time() * 1000)
        self.last_cmd_counter = CMD_COUNTER_BASE - 1
        self._lock = threading.Lock()
        self.changed = threading.Event()        # komut gelince ana döngüyü uyandırır
        # Cihaza özel durum
        self.period = float(period or DEVICES[device_id].period_sec or HEARTBEAT_SEC)
        self.enable = 1                         # mo01
        self.motion = 0                         # mo01
        self.on, self.brightness = 1, 70        # lb01

    # --- telemetri -------------------------------------------------------------------
    def reading(self) -> dict[str, float | int]:
        if self.device_id == "th01":
            if self.hot:
                t = self.rng.uniform(31, 34)
            else:
                t = 22 + 1.5 * math.sin(time.time() / 600) + self.rng.gauss(0, 0.15)
            return {"t": round(t, 1), "h": int(45 + 3 * math.sin(time.time() / 900) + self.rng.randint(-1, 1))}
        if self.device_id == "mo01":
            return {"m": self.motion if self.enable else 0}
        return {"on": self.on, "b": self.brightness}          # lb01

    def _seal(self, payload: dict) -> bytes:
        with self._lock:
            counter = self.counter
            self.counter += 1
        if self.key is None:
            return json.dumps(payload).encode("utf-8")
        return envelope.seal(self.key, self.device_id, counter, payload)

    def send_telemetry(self, payload: dict | None = None) -> None:
        payload = self.reading() if payload is None else payload
        self.publish(topic(self.device_id, "telemetry"), self._seal(payload))
        logger.info("%s telemetri %s", self.device_id, json.dumps(payload))

    def send_ack(self, cmd_id: object, ok: bool, err: str | None = None) -> None:
        body: dict = {"id": cmd_id, "ok": ok}
        if err:
            body["err"] = err
        self.publish(topic(self.device_id, "ack"), self._seal(body))
        logger.info("%s ACK %s", self.device_id, json.dumps(body, ensure_ascii=False))

    def step_motion(self) -> bool:
        """mo01: rastgele hareket olayı. Durum değiştiyse True (hemen gönderilmeli)."""
        if self.device_id != "mo01" or not self.enable:
            return False
        if self.rng.random() < 0.15:            # ~ her 7 sn'de bir değişim
            self.motion = 1 - self.motion
            return True
        return False

    # --- komutlar --------------------------------------------------------------------
    def verify_command(self, packet: bytes, now: int | None = None) -> dict | None:
        """Bölüm 3'teki kabul kuralları. Geçerse komut sözlüğü, geçmezse None (ekrana yazar)."""
        if self.key is None:
            logger.warning("%s: şifresiz modda komut işlenmez", self.device_id)
            return None
        now = int(time.time()) if now is None else now
        try:
            header, cmd = envelope.open(self.key, packet)
        except envelope.EnvelopeAuthError:
            logger.warning("%s komut yok sayıldı: bad_tag", self.device_id)
            return None
        except envelope.EnvelopeError as exc:
            logger.warning("%s komut yok sayıldı: bad_format (%s)", self.device_id, exc)
            return None
        if header.device_id != self.device_id:
            logger.warning("%s komut yok sayıldı: başka cihaza ait (%s)", self.device_id, header.device_id)
            return None
        with self._lock:
            if header.counter < CMD_COUNTER_BASE or header.counter <= self.last_cmd_counter \
                    or abs(now - header.timestamp) > REPLAY_WINDOW_SEC:
                logger.warning("%s komut yok sayıldı: replay (sayaç=%d, zaman=%d)",
                               self.device_id, header.counter, header.timestamp)
                return None
            if not isinstance(cmd, dict):
                logger.warning("%s komut yok sayıldı: bad_format (JSON nesne değil)", self.device_id)
                return None
            self.last_cmd_counter = header.counter
        return cmd

    def handle_command(self, packet: bytes, now: int | None = None) -> bool:
        """Komutu doğrular, uygular, ACK ve yeni durumu yollar. ACK gönderildiyse True."""
        cmd = self.verify_command(packet, now)
        if cmd is None:
            return False
        cmd_id, name, value = cmd.get("id"), cmd.get("c"), cmd.get("v")
        spec = self.commands.get(name)
        if spec is None:
            logger.warning("%s komut %s: bilinmeyen komut %r", self.device_id, cmd_id, name)
            self.send_ack(cmd_id, False, "bilinmeyen komut")
            return True
        if isinstance(value, bool) or not isinstance(value, int) or not spec.min <= value <= spec.max:
            logger.warning("%s komut %s: geçersiz değer %s=%r", self.device_id, cmd_id, name, value)
            self.send_ack(cmd_id, False, "geçersiz değer")
            return True
        if name == "period":
            self.period = float(value)
        elif name == "enable":
            self.enable = value
            if not value:
                self.motion = 0
        elif name == "power":
            self.on = value
        elif name == "brightness":
            self.brightness = value
        logger.info("%s komut %s uygulandı: %s=%d", self.device_id, cmd_id, name, value)
        self.send_ack(cmd_id, True)
        self.send_telemetry()                   # yeni durum hemen
        self.changed.set()
        return True

    # --- döngü -----------------------------------------------------------------------
    def run(self, count: int = 0, stop: threading.Event | None = None) -> None:
        """count telemetri gönderince durur (0: sürekli). th01 her `period` sn'de, mo01/lb01
        değişince ve her `period` sn'de (vars. 60) gönderir."""
        stop = stop or threading.Event()
        sent = 0
        next_tel = time.monotonic()
        while not stop.is_set() and (count == 0 or sent < count):
            now = time.monotonic()
            if now >= next_tel or self.step_motion():
                self.send_telemetry()
                sent += 1
                next_tel = now + self.period
            # 1 sn'lik adımlarla bekle; komut gelirse (period değişti vb.) erken uyan
            if self.changed.wait(timeout=max(0.0, min(1.0, next_tel - time.monotonic()))):
                self.changed.clear()
                next_tel = min(next_tel, time.monotonic() + self.period)


def run_device(device_id: str, *, host: str, port: int, username: str, password: str,
               count: int = 0, interval: float | None = None, seed: int | None = None,
               encrypted: bool = True, hot: bool = False, stop: threading.Event | None = None) -> None:
    """Bir cihazı broker'a bağlar ve `count` telemetri gönderene kadar çalıştırır (0: sürekli)."""
    key = device_key(device_id) if encrypted else None
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=device_id, protocol=mqtt.MQTTv311)
    client.username_pw_set(username, password)
    client.will_set(topic(device_id, "status"), "offline", qos=1, retain=True)

    def publish(t: str, data: bytes) -> None:
        client.publish(t, data, qos=1)

    dev = MqttDevice(device_id, key, publish, seed=seed, hot=hot, period=interval)
    connected = threading.Event()

    def on_connect(c, _userdata, _flags, reason_code, _props) -> None:
        if reason_code.is_failure:
            logger.error("%s: broker bağlantıyı reddetti: %s (kullanıcı/parola/ACL?)", device_id, reason_code)
            return
        # Her (yeniden) bağlanışta: durum + komut aboneliği
        c.publish(topic(device_id, "status"), "online", qos=1, retain=True)
        if dev.commands:
            c.subscribe(topic(device_id, "cmd"), qos=1)
        logger.info("%s broker'a bağlandı, komut topic'i: %s", device_id, topic(device_id, "cmd"))
        connected.set()

    def on_message(_c, _userdata, msg: mqtt.MQTTMessage) -> None:
        try:
            dev.handle_command(bytes(msg.payload))
        except Exception:                       # bozuk komut paho iş parçacığını öldürmesin
            logger.exception("%s: komut işlenemedi", device_id)

    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(host, port, keepalive=30)
    client.loop_start()
    try:
        if not connected.wait(timeout=10):
            raise RuntimeError(f"{device_id}: broker'a bağlanılamadı ({host}:{port})")
        dev.run(count, stop)
    finally:
        client.publish(topic(device_id, "status"), "offline", qos=1, retain=True).wait_for_publish(timeout=5)
        client.disconnect()
        client.loop_stop()


def publish_sensor(device_id: str, *, host: str, port: int, username: str, password: str,
                   count: int, interval: float | None, seed: int | None = None,
                   encrypted: bool = True, hot: bool = False) -> None:
    """Eski adla uyumluluk: run_device() ile aynı."""
    run_device(device_id, host=host, port=port, username=username, password=password, count=count,
               interval=interval, seed=seed, encrypted=encrypted, hot=hot)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MQTT cihaz simülatörleri (th01, mo01, lb01)")
    parser.add_argument("--device", choices=(*MQTT_DEVICES, "all"), default="all")
    parser.add_argument("--count", type=int, default=0, help="cihaz başına telemetri sayısı (0: sürekli)")
    parser.add_argument("--interval", type=float, default=None,
                        help="telemetri aralığı, sn (vars. th01 5, mo01/lb01 60 + olaylar)")
    parser.add_argument("--seed", type=int, help="tekrarlanabilir veri için tohum")
    parser.add_argument("--hot", action="store_true", help="th01 sıcaklığını 30 °C üzerine çıkar")
    parser.add_argument("--plaintext", action="store_true",
                        help="yalnızca yerel ACL duman denemesi; şifrelenmemiş JSON yollar")
    parser.add_argument("--host", default=os.getenv("MQTT_HOST", "localhost"))
    parser.add_argument("--port", type=int, default=int(os.getenv("MQTT_PORT", "1883")))
    parser.add_argument("--username", default=os.getenv("MQTT_SENSOR_USER", ""))
    parser.add_argument("--password", help="tek cihaz için parola; varsayılan .env'deki MQTT_PASS_<ID>")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    devices = list(MQTT_DEVICES) if args.device == "all" else [args.device]
    if args.plaintext and len(devices) != 1:
        parser.error("--plaintext yalnızca tek cihazla kullanılabilir")
    if args.count < 0 or (args.interval is not None and args.interval <= 0):
        parser.error("count ≥ 0 ve interval > 0 olmalı")

    jobs = []
    for device_id in devices:
        password = args.password or os.getenv(f"MQTT_PASS_{device_id.upper()}", "")
        if not password:
            logger.error("MQTT_PASS_%s .env değişkeni gerekli", device_id.upper())
            return 1
        jobs.append(dict(device_id=device_id, host=args.host, port=args.port,
                         username=args.username or device_id, password=password, count=args.count,
                         interval=args.interval, seed=args.seed, encrypted=not args.plaintext,
                         hot=args.hot))

    stop = threading.Event()
    errors: list[str] = []

    def worker(job: dict) -> None:
        try:
            run_device(**job, stop=stop)
        except (KeyError, OSError, RuntimeError, ValueError) as exc:
            errors.append(str(exc))
            logger.error("%s durdu: %s", job["device_id"], exc)

    # Üç cihaz aynı anda çalışır (her biri kendi iş parçacığında, kendi MQTT bağlantısıyla)
    threads = [threading.Thread(target=worker, args=(j,), name=j["device_id"], daemon=True) for j in jobs]
    for t in threads:
        t.start()
    try:
        while any(t.is_alive() for t in threads):
            time.sleep(0.5)
    except KeyboardInterrupt:
        logger.info("durduruluyor...")
        stop.set()
        for t in threads:
            t.join(timeout=6)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
