r"""Şifreli zarf: seal() ile paketle, open() ile aç.

Zarf biçimi (37 bayt ek yük + şifreli veri):

    | ver (1) | cihaz_id (4) | sayaç (8) | zaman (4) | nonce_rnd (4) | ciphertext (n) | tag (16) |
     \________ associated data (AD, 17 bayt) _______/

- AD şifrelenmez ama tag ile korunur: bir baytı bile değişirse open() reddeder.
- Nonce (16 bayt) = cihaz_id (4) || sayaç (8) || nonce_rnd (4).
  Aynı anahtarla aynı nonce asla iki kez kullanılmamalı; sayaç bunu garanti eder.
- İçerik kısa anahtarlı JSON: {"t": 23.4, "h": 41}

Bu modül yalnızca şifreleme ve doğrulama yapar. Replay kontrolü
(sayaç <= son_sayaç, 60 sn zaman penceresi) edge'in işidir (#6).

Kullanım (builtin open() ile karışmasın diye modülü içe aktarın):

    from common.crypto import envelope
    paket = envelope.seal(anahtar, "th01", 1, {"t": 23.4, "h": 41})
    baslik, veri = envelope.open(anahtar, paket)
"""
from __future__ import annotations

import json
import secrets
import struct
import time
from dataclasses import dataclass

from common.crypto.ascon import ascon_decrypt, ascon_encrypt

VERSION = 1
KEY_LEN = 16
TAG_LEN = 16
RND_LEN = 4

# > big-endian, B: 1 bayt, 4s: 4 baytlık metin, Q: 8 bayt, I: 4 bayt
_AD_FORMAT = ">B4sQI"
AD_LEN = struct.calcsize(_AD_FORMAT)        # 17
HEADER_LEN = AD_LEN + RND_LEN               # 21
OVERHEAD = HEADER_LEN + TAG_LEN             # 37


class EnvelopeError(ValueError):
    """Zarfla ilgili tüm hataların ortak üst sınıfı."""


class EnvelopeFormatError(EnvelopeError):
    """Paket bozuk: boyu kısa, sürüm yanlış ya da içerik JSON değil."""


class EnvelopeAuthError(EnvelopeError):
    """Tag doğrulanamadı: anahtar yanlış ya da paket değiştirilmiş (tamper)."""


@dataclass(frozen=True)
class Header:
    version: int
    device_id: str
    counter: int
    timestamp: int


def _check_key(key: bytes) -> None:
    if len(key) != KEY_LEN:
        raise ValueError(f"anahtar {KEY_LEN} bayt olmalı, {len(key)} bayt geldi")


def _device_id_bytes(device_id: str) -> bytes:
    raw = device_id.encode("ascii")
    if len(raw) != 4:
        raise ValueError(f"cihaz_id 4 karakter olmalı (ör. 'th01'): {device_id!r}")
    return raw


def seal(key: bytes, device_id: str, counter: int, payload: dict,
         timestamp: int | None = None) -> bytes:
    """payload'ı JSON'a çevirip Ascon-AEAD128 ile şifreler, zarfı döndürür.

    counter her mesajda artmalı (cihaz son değeri saklar).
    timestamp verilmezse şimdiki Unix zamanı (saniye) kullanılır.
    """
    _check_key(key)
    dev = _device_id_bytes(device_id)
    if not 0 <= counter < 2**64:
        raise ValueError("sayaç 0 ile 2^64-1 arasında olmalı")
    if timestamp is None:
        timestamp = int(time.time())

    ad = struct.pack(_AD_FORMAT, VERSION, dev, counter, timestamp)
    rnd = secrets.token_bytes(RND_LEN)
    nonce = dev + struct.pack(">Q", counter) + rnd

    plaintext = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ct_and_tag = ascon_encrypt(key, nonce, ad, plaintext)   # sonundaki 16 bayt tag
    return ad + rnd + ct_and_tag


def parse_header(packet: bytes) -> Header:
    """Şifre çözmeden başlığı okur (edge, anahtarı seçmek için cihaz_id'ye bakar).

    Dikkat: bu değerler open() başarılı olana kadar doğrulanmamıştır.
    """
    if len(packet) < OVERHEAD:
        raise EnvelopeFormatError(f"paket çok kısa: {len(packet)} < {OVERHEAD} bayt")
    version, dev, counter, timestamp = struct.unpack(_AD_FORMAT, packet[:AD_LEN])
    if version != VERSION:
        raise EnvelopeFormatError(f"bilinmeyen sürüm: {version}")
    try:
        device_id = dev.decode("ascii")
    except UnicodeDecodeError:
        raise EnvelopeFormatError("cihaz_id ASCII değil") from None
    return Header(version, device_id, counter, timestamp)


def open(key: bytes, packet: bytes) -> tuple[Header, dict]:
    """Zarfı doğrular ve çözer. (Header, payload) döndürür.

    Tag tutmazsa EnvelopeAuthError, paket bozuksa EnvelopeFormatError fırlatır.
    """
    _check_key(key)
    header = parse_header(packet)

    ad = packet[:AD_LEN]
    rnd = packet[AD_LEN:HEADER_LEN]
    nonce = ad[1:5] + ad[5:13] + rnd          # cihaz_id || sayaç || rnd
    plaintext = ascon_decrypt(key, nonce, ad, packet[HEADER_LEN:])
    if plaintext is None:
        raise EnvelopeAuthError("tag doğrulanamadı (yanlış anahtar ya da değiştirilmiş paket)")

    try:
        payload = json.loads(plaintext)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise EnvelopeFormatError("içerik geçerli JSON değil") from None
    return header, payload
