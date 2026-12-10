"""Ascon-AEAD128 bilinen cevap testleri (KAT: Known Answer Test).

Doğru algoritmayı (NIST SP 800-232) kullandığımızı kanıtlar. Yanlış sürüm
(ör. PyPI'daki eski 'ascon' paketi) burada hemen kalır.
KAT dosyası: github.com/ascon/ascon-c > crypto_aead/asconaead128/LWC_AEAD_KAT_128_128.txt
"""
from pathlib import Path

import pytest

from common.crypto.ascon import ascon_decrypt, ascon_encrypt

KAT_FILE = Path(__file__).parent / "data" / "LWC_AEAD_KAT_128_128.txt"


def load_kat() -> list[dict]:
    """Dosyayı 'Anahtar = Değer' bloklarına ayırır; boş satır yeni kayıt demek."""
    vectors, current = [], {}
    for line in KAT_FILE.read_text().splitlines():
        line = line.strip()
        if not line:
            if current:
                vectors.append(current)
                current = {}
            continue
        name, _, value = line.partition("=")
        current[name.strip()] = value.strip()
    if current:
        vectors.append(current)
    return vectors


VECTORS = load_kat()


def test_plandaki_ilk_vektor():
    """Plan: anahtar 00..0F, nonce 10..1F, boş AD ve boş mesaj -> bu tag."""
    key = bytes(range(16))
    nonce = bytes(range(16, 32))
    assert ascon_encrypt(key, nonce, b"", b"").hex().upper() == "4F9C278211BEC9316BF68F46EE8B2EC6"


def test_kat_dosyasi_tam():
    assert len(VECTORS) == 1089


@pytest.mark.parametrize("v", VECTORS, ids=lambda v: f"Count{v['Count']}")
def test_kat(v):
    key, nonce = bytes.fromhex(v["Key"]), bytes.fromhex(v["Nonce"])
    pt, ad, ct = bytes.fromhex(v["PT"]), bytes.fromhex(v["AD"]), bytes.fromhex(v["CT"])
    assert ascon_encrypt(key, nonce, ad, pt) == ct      # şifreleme beklenen çıktıyı veriyor
    assert ascon_decrypt(key, nonce, ad, ct) == pt      # çözme geri getiriyor
