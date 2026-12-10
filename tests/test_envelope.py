"""seal()/open() testleri: gidiş-dönüş, tamper, yanlış anahtar, bozuk paket."""
import pytest

from common.crypto import envelope
from common.crypto.envelope import EnvelopeAuthError, EnvelopeFormatError

KEY = bytes(range(16))
PAYLOAD = {"t": 23.4, "h": 41}


def test_gidis_donus():
    paket = envelope.seal(KEY, "th01", 7, PAYLOAD, timestamp=1_800_000_000)
    baslik, veri = envelope.open(KEY, paket)
    assert veri == PAYLOAD
    assert baslik == envelope.Header(1, "th01", 7, 1_800_000_000)


def test_ek_yuk_37_bayt():
    paket = envelope.seal(KEY, "th01", 1, PAYLOAD)
    json_boyu = len(b'{"t":23.4,"h":41}')
    assert len(paket) == json_boyu + envelope.OVERHEAD == json_boyu + 37


def test_ayni_mesaj_her_seferinde_farkli_sifreli():
    # nonce_rnd rastgele olduğu için aynı sayaçla bile çıktı farklı
    assert envelope.seal(KEY, "th01", 1, PAYLOAD) != envelope.seal(KEY, "th01", 1, PAYLOAD)


def test_veri_okunamiyor():
    paket = envelope.seal(KEY, "th01", 1, {"durum": "gizli"})
    assert b"gizli" not in paket


@pytest.mark.parametrize("i", range(0, 17 + 4 + 17 + 16))
def test_herhangi_bir_bayt_degisirse_reddedilir(i):
    paket = bytearray(envelope.seal(KEY, "th01", 1, PAYLOAD))
    paket[i] ^= 0x01                     # tek bir biti çevir (tamper)
    with pytest.raises((EnvelopeAuthError, EnvelopeFormatError)):
        envelope.open(KEY, bytes(paket))


def test_sayac_degisirse_tag_hatasi():
    paket = bytearray(envelope.seal(KEY, "th01", 1, PAYLOAD))
    paket[12] ^= 0x01                    # sayacın son baytı (1 -> 0)
    with pytest.raises(EnvelopeAuthError):
        envelope.open(KEY, bytes(paket))


def test_yanlis_anahtar():
    paket = envelope.seal(KEY, "th01", 1, PAYLOAD)
    with pytest.raises(EnvelopeAuthError):
        envelope.open(bytes(16), paket)


def test_kisa_paket():
    with pytest.raises(EnvelopeFormatError):
        envelope.open(KEY, b"\x01" * 36)


def test_bilinmeyen_surum():
    paket = bytearray(envelope.seal(KEY, "th01", 1, PAYLOAD))
    paket[0] = 2
    with pytest.raises(EnvelopeFormatError):
        envelope.open(KEY, bytes(paket))


def test_parse_header_anahtarsiz_okur():
    paket = envelope.seal(KEY, "mo01", 42, PAYLOAD, timestamp=123)
    assert envelope.parse_header(paket) == envelope.Header(1, "mo01", 42, 123)


@pytest.mark.parametrize("anahtar, cihaz", [(bytes(15), "th01"), (KEY, "th1"), (KEY, "th001")])
def test_gecersiz_girdi(anahtar, cihaz):
    with pytest.raises(ValueError):
        envelope.seal(anahtar, cihaz, 1, PAYLOAD)
