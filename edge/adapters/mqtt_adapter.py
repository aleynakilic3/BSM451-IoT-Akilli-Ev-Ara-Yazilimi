"""Edge MQTT adaptörü (#6): broker'dan telemetri/ACK/durum alır, komutları yayınlar.

CONTRACTS.md bölüm 5, 8 ve 9. Adaptör yalnızca baytları taşır: şifre çözmez, veritabanına
dokunmaz; doğrulamayı edge çekirdeği (edge/core.py) yapar.

| Topic                      | Yön          | Ne yapılır                              |
|----------------------------|--------------|-----------------------------------------|
| ev/+/+/telemetry           | cihaz → edge | core.ingest(paket, "mqtt", "telemetry") |
| ev/+/+/ack                 | cihaz → edge | core.ingest(paket, "mqtt", "ack")       |
| ev/+/+/status              | cihaz → edge | core.set_status(id, "online"/"offline") |
| ev/<oda>/<id>/cmd          | edge → cihaz | core.next_command(id) her 1 sn sorulur  |

paho-mqtt kendi iş parçacığında (thread) çalışır; gelen mesajlar asyncio döngüsüne
`run_coroutine_threadsafe` ile aktarılır.

edge/main.py içinde:

    adapter = MqttAdapter.from_env()
    await adapter.start()          # bağlanır (broker kapalıysa arka planda tekrar dener)
    ...
    await adapter.stop()
"""
from __future__ import annotations

import asyncio
import logging
import os

import paho.mqtt.client as mqtt

from common.devices import DEVICES, topic
from edge import core

logger = logging.getLogger("iot.edge.mqtt")

SUBSCRIPTIONS = [("ev/+/+/telemetry", 1), ("ev/+/+/ack", 1), ("ev/+/+/status", 1)]
COMMAND_POLL_SEC = 1.0
MAX_PACKET = 1024           # HTTP ile aynı sınır; daha büyük mesaj çözülmeden atılır
# Komut alan MQTT cihazları (th01, mo01, lb01)
MQTT_COMMAND_DEVICES = [d.id for d in DEVICES.values() if d.protocol == "mqtt" and d.commands]


def parse_topic(t: str) -> tuple[str, str] | None:
    """'ev/salon/th01/telemetry' -> ('th01', 'telemetry'); biçim uymazsa None."""
    parts = t.split("/")
    if len(parts) != 4 or parts[0] != "ev":
        return None
    return parts[2], parts[3]


class MqttAdapter:
    def __init__(self, host: str = "localhost", port: int = 1883, username: str = "edge",
                 password: str = "", client_id: str = "edge-01") -> None:
        self.host, self.port = host, port
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id,
                                  protocol=mqtt.MQTTv311)
        self.client.username_pw_set(username, password)
        self.client.reconnect_delay_set(min_delay=1, max_delay=30)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self.loop: asyncio.AbstractEventLoop | None = None
        self._cmd_task: asyncio.Task | None = None

    @classmethod
    def from_env(cls) -> MqttAdapter:
        return cls(host=os.getenv("MQTT_HOST", "localhost"),
                   port=int(os.getenv("MQTT_PORT", "1883")),
                   username=os.getenv("MQTT_EDGE_USER", "edge"),
                   password=os.getenv("MQTT_EDGE_PASSWORD", ""),
                   client_id=os.getenv("EDGE_ID", "edge-01"))

    # --- yaşam döngüsü -----------------------------------------------------------------
    async def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        # connect_async: broker henüz açık değilse program çökmez, paho tekrar dener.
        self.client.connect_async(self.host, self.port, keepalive=30)
        self.client.loop_start()
        self._cmd_task = asyncio.create_task(self._command_loop())
        logger.info("MQTT adaptörü başlatıldı: %s:%d", self.host, self.port)

    async def stop(self) -> None:
        if self._cmd_task:
            self._cmd_task.cancel()
            try:
                await self._cmd_task
            except asyncio.CancelledError:
                pass
        self.client.disconnect()
        self.client.loop_stop()

    # --- paho geri çağrıları (paho'nun iş parçacığında çalışır) --------------------------
    def _on_connect(self, client, _userdata, _flags, reason_code, _props) -> None:
        if reason_code.is_failure:
            logger.error("broker bağlantıyı reddetti: %s (kullanıcı/parola/ACL?)", reason_code)
            return
        # Her (yeniden) bağlanışta abone ol: bağlantı koparsa abonelikler kaybolur.
        client.subscribe(SUBSCRIPTIONS)
        logger.info("broker'a bağlandı, abone olundu: %s", ", ".join(t for t, _ in SUBSCRIPTIONS))

    def _on_disconnect(self, _client, _userdata, _flags, reason_code, _props) -> None:
        logger.warning("broker bağlantısı koptu (%s), yeniden denenecek", reason_code)

    def _on_message(self, _client, _userdata, msg: mqtt.MQTTMessage) -> None:
        if self.loop is None:
            return
        asyncio.run_coroutine_threadsafe(self.handle(msg.topic, bytes(msg.payload)), self.loop)

    # --- asıl iş (asyncio döngüsünde) ----------------------------------------------------
    async def handle(self, t: str, payload: bytes) -> str | None:
        """Bir MQTT mesajını çekirdeğe verir. ingest sonucunu (ya da None) döndürür."""
        parsed = parse_topic(t)
        if parsed is None:
            logger.debug("tanınmayan topic: %s", t)
            return None
        device_id, channel = parsed
        try:
            if channel == "status":
                await core.set_status(device_id, payload.decode("utf-8", "replace").strip())
                return None
            if channel not in ("telemetry", "ack"):
                return None
            if len(payload) > MAX_PACKET:
                logger.warning("MQTT %s: %d bayt > %d, yok sayıldı", t, len(payload), MAX_PACKET)
                return None
            status = await core.ingest(payload, "mqtt", channel)
        except Exception:                                  # çekirdek hatası abonelikleri düşürmesin
            logger.exception("MQTT mesajı işlenemedi: %s", t)
            return None
        if status != "ok":
            logger.info("MQTT %s reddedildi: %s", t, status)
        return status

    async def _command_loop(self) -> None:
        """Her COMMAND_POLL_SEC'te MQTT cihazlarının bekleyen komutlarını cmd topic'ine yayınlar."""
        while True:
            try:
                await self.publish_pending()
            except Exception:
                logger.exception("komut yayınlanamadı")
            await asyncio.sleep(COMMAND_POLL_SEC)

    async def publish_pending(self) -> int:
        if not self.client.is_connected():
            return 0
        sent = 0
        for device_id in MQTT_COMMAND_DEVICES:
            packet = await core.next_command(device_id)
            if packet is None:
                continue
            self.client.publish(topic(device_id, "cmd"), packet, qos=1)
            sent += 1
        return sent
