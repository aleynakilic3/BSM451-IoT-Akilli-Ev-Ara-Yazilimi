"""Ascon envelope ile MQTT üzerinden örnek telemetri gönderen sensörler."""
from __future__ import annotations

import argparse
import json
import logging
import os
import random
import sys
import time
from collections.abc import Callable

import paho.mqtt.client as mqtt

from common.devices import device_key, topic
from common.crypto.envelope import seal

logger = logging.getLogger("iot.mqtt_simulator")
SENSORS: dict[str, Callable[[random.Random, bool], dict[str, float | int]]] = {
    "th01": lambda rng, hot: {"t": round(rng.uniform(31, 34) if hot else rng.uniform(21, 23), 1), "h": rng.randint(42, 48)},
    "mo01": lambda rng, _hot: {"m": rng.choice((0, 1))},
    "lb01": lambda rng, _hot: {"on": rng.choice((0, 1)), "b": rng.randint(0, 100)},
}


def _connected(client: mqtt.Client, userdata: str, _flags: dict, reason_code: object, _properties: object) -> None:
    if reason_code != 0:
        logger.error("Broker bağlantısı reddedildi: %s", reason_code)
    else:
        logger.info("Broker'a bağlandı")
        client.publish(topic(userdata, "status"), "online", qos=1, retain=True)


def publish_sensor(
    device_id: str, *, host: str, port: int, username: str, password: str,
    count: int, interval: float, seed: int | None = None,
    encrypted: bool = True, hot: bool = False,
) -> None:
    """Bir sensörü çalıştırıp `count` mesaj yayınlar; count=0 sınırsız sürer."""
    if device_id not in SENSORS:
        raise ValueError(f"bilinmeyen sensör: {device_id}; seçenekler: {', '.join(SENSORS)}")
    if count < 0 or interval < 0:
        raise ValueError("count ve interval negatif olamaz")

    key = device_key(device_id) if encrypted else None
    rng = random.Random(seed)
    sensor_topic = topic(device_id, "telemetry")
    client = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id=device_id,
        protocol=mqtt.MQTTv311,
    )
    client.username_pw_set(username, password)
    client.user_data_set(device_id)
    client.on_connect = _connected
    client.will_set(topic(device_id, "status"), "offline", qos=1, retain=True)
    client.connect(host, port, keepalive=30)
    client.loop_start()
    try:
        counter = int(time.time() * 1000)
        published = 0
        while count == 0 or published < count:
            payload = SENSORS[device_id](rng, hot)
            packet = seal(key, device_id, counter, payload) if key else json.dumps(payload).encode("utf-8")
            info = client.publish(sensor_topic, packet, qos=1)
            info.wait_for_publish(timeout=10)
            if not info.is_published():
                raise RuntimeError(f"yayın tamamlanmadı: {sensor_topic}")
            logger.info("%s sayaç=%d topic=%s veri=%s", device_id, counter, sensor_topic, json.dumps(payload))
            published += 1
            counter += 1
            if count == 0 or published < count:
                time.sleep(interval)
    finally:
        offline = client.publish(topic(device_id, "status"), "offline", qos=1, retain=True)
        offline.wait_for_publish(timeout=5)
        client.disconnect()
        client.loop_stop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", choices=(*SENSORS, "all"), default="all")
    parser.add_argument("--count", type=int, default=10, help="sensör başına mesaj (0: sürekli)")
    parser.add_argument("--interval", type=float, default=2.0, help="mesaj aralığı, saniye")
    parser.add_argument("--seed", type=int, help="tekrarlanabilir payload için rastgelelik tohumu")
    parser.add_argument("--hot", action="store_true", help="th01 sıcaklığını 30 °C üzerine çıkar")
    parser.add_argument("--plaintext", action="store_true", help="yalnızca yerel ACL duman denemesi; şifrelenmemiş JSON yollar")
    parser.add_argument("--host", default=os.getenv("MQTT_HOST", "localhost"))
    parser.add_argument("--port", type=int, default=int(os.getenv("MQTT_PORT", "1883")))
    parser.add_argument("--username", default=os.getenv("MQTT_SENSOR_USER", ""))
    parser.add_argument("--password", help="tek sensör için parola; varsayılan .env'deki MQTT_PASS_<ID>")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    devices = list(SENSORS) if args.device == "all" else [args.device]
    if args.plaintext and len(devices) != 1:
        parser.error("--plaintext yalnızca tek sensörle kullanılabilir")
    try:
        for device_id in devices:
            password = args.password or os.getenv(f"MQTT_PASS_{device_id.upper()}", "")
            if not password:
                raise ValueError(f"MQTT_PASS_{device_id.upper()} .env değişkeni gerekli")
            publish_sensor(
                device_id, host=args.host, port=args.port,
                username=args.username or device_id, password=password,
                count=args.count, interval=args.interval, seed=args.seed,
                encrypted=not args.plaintext, hot=args.hot,
            )
    except (OSError, RuntimeError, ValueError) as exc:
        logger.error("Simülatör durdu: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
