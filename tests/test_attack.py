"""Saldırı scripti (#12): her saldırı CONTRACTS.md bölüm 13'teki sonuca takılmalı."""
import pytest

from common.crypto import envelope
from devices import attack

KEY = bytes(range(16))
NOW = 1_800_000_000


def _verifier():
    return attack.ReferenceVerifier({"th01": KEY}, clock=lambda: NOW)


def _paket(sayac=1_000, zaman=NOW):
    return envelope.seal(KEY, "th01", sayac, {"t": 23.4, "h": 41}, timestamp=zaman)


@pytest.mark.parametrize("a", attack.build_attacks(_paket()), ids=lambda a: a.name)
def test_saldiri_beklenen_sonuca_takilir(a):
    v = _verifier()
    assert v.check(_paket()) == "ok"          # önce meşru paket kabul edilir
    assert v.check(a.packet) == a.expected


def test_eski_paket_replay():
    v = _verifier()
    assert v.check(_paket(sayac=5, zaman=NOW - 61)) == "replay"


def test_saldirilar_sayaci_bozmaz():
    v = _verifier()
    p = _paket()
    v.check(p)
    for a in attack.build_attacks(p):
        v.check(a.packet)
    assert v.last_counter["th01"] == 1_000
    assert v.check(_paket(sayac=1_001)) == "ok"


def test_tamper_baslik_sayaci_buyutur():
    p = _paket()
    t = attack.tamper_header_counter(p)
    assert envelope.parse_header(t).counter == 1_000 + attack.HEADER_COUNTER_JUMP
    assert t[13:] == p[13:]


def test_tamper_tek_bit():
    p = _paket()
    t = attack.tamper_ciphertext(p)
    assert sum(x != y for x, y in zip(p, t)) == 1 and t[30] == p[30] ^ 1


def test_offline_demo_hepsi_gecer(capsys):
    assert attack.run_offline("th01") is True
    assert "Hepsi beklendiği gibi" in capsys.readouterr().out
