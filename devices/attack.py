"""Saldırı scripti (#12): Ascon şifreli MQTT telemetrisine replay ve tamper saldırıları.

Senaryo (CONTRACTS.md bölüm 13): saldırgan broker'a erişmiş (ACL'deki `attacker`
kullanıcısı), paketleri okuyup yeniden yayınlayabiliyor ama cihaz anahtarını bilmiyor.

| Saldırı              | Nasıl                                           | Beklenen edge sonucu |
|----------------------|-------------------------------------------------|----------------------|
| replay               | yakalanan paketi aynen tekrar yayınla           | replay               |
| eski paket           | 60 sn'den eski paketi gönder                    | replay               |
| tamper (şifreli)     | b[30] ^= 1                                      | bad_tag              |
| tamper (başlık)      | sayacı (bayt 5–12) büyüt                        | bad_tag              |
| sahte cihaz          | cihaz_id = zz99                                 | unknown_device       |
| bozuk paket          | 10 baytlık rastgele veri                        | bad_format           |

İki kip var (ikisi de repo kökünden çalışır):

    # 1) Çevrimdışı: broker/edge gerekmez. Sahte bir cihaz anahtarıyla paket üretir,
    #    saldırıları bölüm 3'teki kabul kurallarını uygulayan referans doğrulayıcıya verir.
    python -m devices.attack --offline

    # 2) Canlı: broker + edge + simülatör çalışırken. attacker olarak bağlanır,
    #    th01 telemetrisinden bir paket yakalar ve saldırıları yayınlar.
    python -m devices.attack --device th01
    python -m devices.attack --device th01 --skip-old          # 60 sn beklemeden
    python -m devices.attack --device th01 --check-api         # sonra /security-events'i say

Canlı kip için .env: MQTT_ATTACKER_USER (vars. attacker), MQTT_ATTACKER_PASSWORD.
Saldırgan cihaz anahtarını KULLANMAZ; yalnızca yakaladığı baytlarla oynar.
"""
from __future__ import annotations

import argparse
import logging
import os
import queue
import secrets
import struct
import sys
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from common.crypto import envelope
from common.devices import DEVICES, REPLAY_WINDOW_SEC, topic

logger = logging.getLogger("iot.attack")

FAKE_DEVICE_ID = "zz99"
FAKE_DEVICE_ROOM = "salon"
COUNTER_SLICE = slice(5, 13)            # başlıktaki 8 baytlık sayaç (bkz. envelope._AD_FORMAT)
TAMPER_INDEX = 30                       # bölüm 13: b[30] ^= 1
HEADER_COUNTER_JUMP = 1_000_000         # replay kontrolüne takılmayacak kadar büyük


# --- Saldırı paketleri (saf fonksiyonlar, anahtar gerektirmez) --------------------

def tamper_ciphertext(packet: bytes, index: int = TAMPER_INDEX) -> bytes:
    """Paketin ortasındaki bir baytın en düşük bitini çevirir."""
    if index >= len(packet):
        raise ValueError(f"paket {len(packet)} bayt, {index}. bayt yok")
    b = bytearray(packet)
    b[index] ^= 1
    return bytes(b)


def tamper_header_counter(packet: bytes, jump: int = HEADER_COUNTER_JUMP) -> bytes:
    """Başlıktaki sayacı büyütür. Sayaç AD'de olduğu için tag artık tutmaz."""
    (counter,) = struct.unpack(">Q", packet[COUNTER_SLICE])
    b = bytearray(packet)
    b[COUNTER_SLICE] = struct.pack(">Q", (counter + jump) % 2**64)
    return bytes(b)


def fake_device_packet(payload: dict | None = None) -> bytes:
    """Kayıtsız cihaz (zz99) adına, rastgele (tahmin edilmiş) bir anahtarla paket."""
    return envelope.seal(secrets.token_bytes(16), FAKE_DEVICE_ID,
                         int(time.time() * 1000), payload or {"t": 99.9, "h": 1})


def garbage_packet(length: int = 10) -> bytes:
    """Zarf biçimine hiç uymayan rastgele veri."""
    return secrets.token_bytes(length)


@dataclass(frozen=True)
class Attack:
    name: str
    expected: str                       # security_events.kind
    packet: bytes
    device_id: str                      # yayınlanacağı topic'teki cihaz


def build_attacks(captured: bytes) -> list[Attack]:
    """Yakalanan geçerli paketten 'eski paket' dışındaki saldırıları üretir."""
    dev = envelope.parse_header(captured).device_id
    return [
        Attack("replay", "replay", captured, dev),
        Attack("tamper_ciphertext", "bad_tag", tamper_ciphertext(captured), dev),
        Attack("tamper_header", "bad_tag", tamper_header_counter(captured), dev),
        Attack("fake_device", "unknown_device", fake_device_packet(), FAKE_DEVICE_ID),
        Attack("bad_format", "bad_format", garbage_packet(), dev),
    ]


# --- Referans doğrulayıcı (bölüm 3 kabul kuralları) ------------------------------

@dataclass
class ReferenceVerifier:
    """Edge'in uygulaması gereken kabul kurallarının küçük bir kopyası.

    Çevrimdışı demo ve testler için. Gerçek edge (#6) Gökçe'nin; bu sınıf onun
    yerine geçmez, yalnızca beklenen sonuçları göstermek içindir.
    """
    keys: dict[str, bytes]
    clock: Callable[[], float] = time.time
    last_counter: dict[str, int] = field(default_factory=dict)

    def check(self, packet: bytes) -> str:
        """'ok' ya da bad_format / unknown_device / bad_tag / replay döndürür."""
        try:
            header = envelope.parse_header(packet)
        except envelope.EnvelopeFormatError:
            return "bad_format"
        key = self.keys.get(header.device_id)
        if key is None:
            return "unknown_device"
        try:
            header, _ = envelope.open(key, packet)
        except envelope.EnvelopeAuthError:
            return "bad_tag"
        except envelope.EnvelopeFormatError:
            return "bad_format"
        if (header.counter <= self.last_counter.get(header.device_id, -1)
                or abs(int(self.clock()) - header.timestamp) > REPLAY_WINDOW_SEC):
            return "replay"
        self.last_counter[header.device_id] = header.counter
        return "ok"


def run_offline(device_id: str = "th01") -> bool:
    """Broker olmadan tüm saldırıları referans doğrulayıcıda dener. Hepsi beklendiği gibiyse True."""
    now = [time.time()]
    key = secrets.token_bytes(16)            # yalnızca bu demo için "cihaz" anahtarı
    verifier = ReferenceVerifier({d: key if d == device_id else secrets.token_bytes(16) for d in DEVICES},
                                 clock=lambda: now[0])
    counter = int(now[0] * 1000)
    payload = {"t": 22.5, "h": 45} if device_id == "th01" else {"m": 1}

    captured = envelope.seal(key, device_id, counter, payload)
    results: list[tuple[str, str, str]] = [("meşru paket", "ok", verifier.check(captured))]
    results += [(a.name, a.expected, verifier.check(a.packet)) for a in build_attacks(captured)]

    # Eski paket: zaman penceresini göstermek için sayacı daha büyük ama
    # 61 sn önce üretilmiş geçerli bir paket (saldırganın sakladığı paket gibi).
    old = envelope.seal(key, device_id, counter + 1, payload, timestamp=int(now[0]) - REPLAY_WINDOW_SEC - 1)
    results.append(("old_packet", "replay", verifier.check(old)))

    # Saldırılardan sonra meşru cihaz hâlâ çalışıyor mu? (sayaç bozulmamış olmalı)
    fresh = envelope.seal(key, device_id, counter + 2, payload)
    results.append(("meşru paket (sonra)", "ok", verifier.check(fresh)))

    print(f"{'saldırı':<22}{'beklenen':<16}{'sonuç':<16}")
    all_ok = True
    for name, expected, got in results:
        ok = expected == got
        all_ok &= ok
        print(f"{name:<22}{expected:<16}{got:<16}{'✓' if ok else '✗ BEKLENMEYEN'}")
    print("Hepsi beklendiği gibi." if all_ok else "Beklenmeyen sonuç var!")
    return all_ok


# --- Canlı kip (MQTT) ----------------------------------------------------------

def _connect(host: str, port: int, user: str, password: str):
    import paho.mqtt.client as mqtt

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id=f"attacker-{secrets.token_hex(3)}", protocol=mqtt.MQTTv311)
    client.username_pw_set(user, password)
    connected: queue.Queue = queue.Queue()
    client.on_connect = lambda c, u, f, rc, p: connected.put(rc)
    client.connect(host, port, keepalive=30)
    client.loop_start()
    rc = connected.get(timeout=10)
    if rc != 0:
        client.loop_stop()
        raise RuntimeError(f"broker bağlantıyı reddetti: {rc}")
    return client


def capture_one(client, device_id: str, timeout: float) -> bytes:
    """Cihazın telemetry topic'inden geçerli biçimli ilk paketi yakalar."""
    inbox: queue.Queue = queue.Queue()
    client.on_message = lambda c, u, msg: inbox.put(msg.payload)
    t = topic(device_id, "telemetry")
    client.subscribe(t, qos=1)
    logger.info("Dinleniyor: %s (en fazla %.0f sn)", t, timeout)
    deadline = time.monotonic() + timeout
    while (left := deadline - time.monotonic()) > 0:
        try:
            payload = inbox.get(timeout=left)
        except queue.Empty:
            break
        try:
            h = envelope.parse_header(payload)
        except envelope.EnvelopeFormatError:
            continue                          # şifresiz/bozuk mesajı yakalamayız
        if h.device_id == device_id:
            client.unsubscribe(t)
            logger.info("Yakalandı: %d bayt, sayaç=%d, zaman=%d", len(payload), h.counter, h.timestamp)
            return bytes(payload)
    raise TimeoutError(f"{t} üzerinde paket gelmedi; simülatör çalışıyor mu?")


def _publish(client, attack: Attack) -> None:
    room = DEVICES[attack.device_id].room if attack.device_id in DEVICES else FAKE_DEVICE_ROOM
    t = f"ev/{room}/{attack.device_id}/telemetry"
    info = client.publish(t, attack.packet, qos=1)
    info.wait_for_publish(timeout=10)
    logger.info("%-18s → %s (%d bayt), beklenen: %s", attack.name, t, len(attack.packet), attack.expected)


def check_api(expected: Counter, since: int) -> bool:
    """Panelin kullandığı /security-events ucundan bu çalıştırmanın olaylarını sayar."""
    import httpx

    api = os.getenv("API_BASE_URL", "http://localhost:8000")
    tok = httpx.post(f"{api}/auth/token", timeout=60, json={
        "username": os.getenv("PANEL_USER") or "admin",
        "password": os.getenv("PANEL_PASSWORD") or "admin"}).json()["access_token"]
    events = httpx.get(f"{api}/security-events", params={"limit": 500}, timeout=60,
                       headers={"Authorization": f"Bearer {tok}"}).json()
    got = Counter(e["kind"] for e in events if e["ts"] >= since)
    ok = all(got[k] >= n for k, n in expected.items())
    for kind, n in sorted(expected.items()):
        print(f"{kind:<16} beklenen ≥{n}  görülen {got[kind]}")
    return ok


def run_live(args: argparse.Namespace) -> bool:
    password = args.password or os.getenv("MQTT_ATTACKER_PASSWORD", "")
    if not password:
        raise ValueError("MQTT_ATTACKER_PASSWORD .env değişkeni (ya da --password) gerekli")
    started = int(time.time())
    client = _connect(args.host, args.port, args.username, password)
    try:
        captured = capture_one(client, args.device, args.capture_timeout)
        captured_at = time.time()
        attacks = build_attacks(captured)
        for attack in attacks:
            _publish(client, attack)
            time.sleep(args.gap)
        if not args.skip_old:
            wait = captured_at + REPLAY_WINDOW_SEC + 2 - time.time()
            if wait > 0:
                logger.info("Eski paket için %.0f sn bekleniyor (--skip-old ile atlanır)", wait)
                time.sleep(wait)
            attacks.append(Attack("old_packet", "replay", captured, args.device))
            _publish(client, attacks[-1])
    finally:
        client.disconnect()
        client.loop_stop()

    print("\nGönderilen saldırılar edge'de şu kayıtları üretmeli (readings'e hiçbiri girmemeli):")
    expected = Counter(a.expected for a in attacks)
    for kind, n in sorted(expected.items()):
        print(f"  {kind:<16} {n} adet")
    if args.check_api:
        time.sleep(args.api_wait)            # edge her 10 sn'de buluta aktarır
        return check_api(expected, started)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replay ve tamper saldırı demosu (#12)")
    parser.add_argument("--offline", action="store_true", help="broker olmadan referans doğrulayıcıda dene")
    parser.add_argument("--device", choices=("th01", "mo01", "lb01"), default="th01")
    parser.add_argument("--host", default=os.getenv("MQTT_HOST", "localhost"))
    parser.add_argument("--port", type=int, default=int(os.getenv("MQTT_PORT", "1883")))
    parser.add_argument("--username", default=os.getenv("MQTT_ATTACKER_USER", "attacker"))
    parser.add_argument("--password", help="varsayılan .env'deki MQTT_ATTACKER_PASSWORD")
    parser.add_argument("--capture-timeout", type=float, default=30.0, help="paket yakalama süresi, sn")
    parser.add_argument("--gap", type=float, default=1.0, help="saldırılar arası bekleme, sn")
    parser.add_argument("--skip-old", action="store_true", help="60 sn bekleyen 'eski paket' saldırısını atla")
    parser.add_argument("--check-api", action="store_true", help="sonunda /security-events'i kontrol et")
    parser.add_argument("--api-wait", type=float, default=15.0, help="API kontrolünden önce bekleme, sn")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        ok = run_offline(args.device) if args.offline else run_live(args)
    except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
        logger.error("Saldırı scripti durdu: %s", exc)
        return 1
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
