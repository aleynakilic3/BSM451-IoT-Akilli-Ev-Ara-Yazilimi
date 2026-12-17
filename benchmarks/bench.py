"""#14 Benchmark: şifreleme maliyeti, zarf ek yükü, process() verimi, edge ingest süresi
ve yerel işlemenin buluta giden trafiği ne kadar azalttığı.

Çalıştırma (repo kökünden):

    python -m benchmarks.bench                 # sonuçlar benchmarks/results/ altına
    python -m benchmarks.bench --quick         # kısa deneme

Çıktı: results/bench.json (ham sayılar) ve results/bench.md (rapora konacak tablolar).

Notlar
- Ascon-AEAD128 repodaki saf Python uygulamasıdır (common/crypto/ascon.py).
  AES-128-GCM ve ChaCha20-Poly1305 'cryptography' paketinden gelir (OpenSSL, C;
  AES'te donanım hızlandırması AES-NI). Süre farkının büyük kısmı algoritmadan
  değil uygulama dilinden gelir; karşılaştırma bu notla okunmalı.
- Paket boyutları üç algoritma için aynı zarf düzeniyle hesaplanır: 17 bayt AD
  (sürüm, cihaz, sayaç, zaman) + rastgele nonce parçası + şifreli veri + 16 bayt tag.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import random
import statistics
import struct
import sys
import tempfile
import time
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM, ChaCha20Poly1305

from common.crypto import envelope
from common.crypto.ascon import ascon_decrypt, ascon_encrypt
from common.devices import DEVICES
from common.models import Aggregate, IngestBatch, Reading
from edge.processing.processor import Processor

RESULTS = Path(__file__).with_name("results")
KEY = bytes(range(16))
AD = struct.pack(">B4sQI", 1, b"th01", 1, 1_700_000_000)

# Cihazların gerçek payload örnekleri (CONTRACTS.md bölüm 2)
SAMPLE_PAYLOADS = {
    "th01": {"t": 23.4, "h": 41},
    "mo01": {"m": 1},
    "lb01": {"on": 1, "b": 70},
    "pl01": {"on": 1, "p": 84.5},
    "dr01": {"o": 0, "bat": 87},
    "hr01": {"bpm": 72},
}


def timeit(fn, n: int, repeat: int = 5) -> dict:
    """fn'i n kez çalıştırır; 'repeat' turun her birinde işlem başı µs. Medyan ve en iyi tur."""
    per_op = []
    for _ in range(repeat):
        t0 = time.perf_counter_ns()
        for _ in range(n):
            fn()
        per_op.append((time.perf_counter_ns() - t0) / n / 1000)
    return {"median_us": statistics.median(per_op), "best_us": min(per_op), "n": n, "repeat": repeat}


# --- 1. AEAD karşılaştırması -------------------------------------------------------------
def bench_aead(sizes: list[int], n: int) -> list[dict]:
    aes, chacha = AESGCM(KEY), ChaCha20Poly1305(bytes(range(32)))
    rows = []
    for size in sizes:
        pt = os.urandom(size)
        n16, n12 = os.urandom(16), os.urandom(12)
        ct_ascon = ascon_encrypt(KEY, n16, AD, pt)
        ct_aes = aes.encrypt(n12, pt, AD)
        ct_ch = chacha.encrypt(n12, pt, AD)
        algos = {
            "Ascon-AEAD128 (saf Python)": (
                lambda: ascon_encrypt(KEY, n16, AD, pt), lambda: ascon_decrypt(KEY, n16, AD, ct_ascon), 16),
            "AES-128-GCM (OpenSSL)": (
                lambda: aes.encrypt(n12, pt, AD), lambda: aes.decrypt(n12, ct_aes, AD), 12),
            "ChaCha20-Poly1305 (OpenSSL)": (
                lambda: chacha.encrypt(n12, pt, AD), lambda: chacha.decrypt(n12, ct_ch, AD), 12),
        }
        for name, (enc, dec, nonce_len) in algos.items():
            k = n if "Ascon" in name else n * 20
            e, d = timeit(enc, k), timeit(dec, k)
            rows.append({
                "algorithm": name, "plaintext_bytes": size,
                "encrypt_us": e["median_us"], "decrypt_us": d["median_us"],
                "nonce_bytes": nonce_len, "tag_bytes": 16,
                "throughput_kib_s": size / 1024 / (e["median_us"] / 1e6) if size else 0.0,
            })
    return rows


# --- 2. Zarf boyutu ve ek yük ------------------------------------------------------------
def bench_sizes() -> list[dict]:
    rows = []
    for dev, payload in SAMPLE_PAYLOADS.items():
        plain_compact = json.dumps(payload, separators=(",", ":")).encode()
        plain_sim = json.dumps(payload).encode()          # --plaintext simülatörün yolladığı biçim
        packet = envelope.seal(bytes(16), dev, 1, payload)
        rows.append({
            "device": dev, "protocol": DEVICES[dev].protocol,
            "json_bytes": len(plain_compact), "plaintext_sim_bytes": len(plain_sim),
            "envelope_bytes": len(packet), "overhead_bytes": len(packet) - len(plain_compact),
            # Ascon nonce'u (16 B) cihaz+sayaçtan türetildiği için yalnız 4 B'lık rastgele kısmı gider.
            # AES-GCM / ChaCha20 ile aynı tasarımda 12 B nonce'un 4 B'ı yine rastgele olurdu: boyut aynı.
            "overhead_pct": 100 * (len(packet) - len(plain_compact)) / len(packet),
        })
    return rows


# --- 3. seal/open ve process() -----------------------------------------------------------
def bench_envelope(n: int) -> dict:
    payload = SAMPLE_PAYLOADS["th01"]
    counter = iter(range(1, 10**9))
    packet = envelope.seal(KEY, "th01", 1, payload)
    return {
        "seal": timeit(lambda: envelope.seal(KEY, "th01", next(counter), payload), n),
        "open": timeit(lambda: envelope.open(KEY, packet), n),
    }


def bench_process(n: int) -> dict:
    rng = random.Random(1)
    proc = Processor()
    state = {"ts": 1_700_000_000, "c": 0, "t": 22.0}

    def one():
        state["c"] += 1
        state["ts"] += 1
        state["t"] += rng.uniform(-0.2, 0.2)
        proc.process("th01", state["c"], state["ts"], {"t": round(state["t"], 1), "h": 45})

    r = timeit(one, n)
    r["msgs_per_s"] = 1e6 / r["median_us"]
    return r


# --- 4. Edge ingest (çöz + doğrula + replay + process + SQLite) --------------------------
async def _bench_ingest(n: int) -> dict:
    from edge import core
    with tempfile.TemporaryDirectory() as tmp:
        await core.init(os.path.join(tmp, "bench.db"), keys={"th01": KEY})
        now = int(time.time())
        base = int(time.time() * 1000)
        packets = [envelope.seal(KEY, "th01", base + i,
                                 {"t": round(22 + (i % 20) * 0.1, 1), "h": 45}, timestamp=now)
                   for i in range(n)]
        lat = []
        t_all = time.perf_counter_ns()
        for p in packets:
            t0 = time.perf_counter_ns()
            status = await core.ingest(p, "mqtt")
            lat.append((time.perf_counter_ns() - t0) / 1000)
            assert status == "ok", status
        total = (time.perf_counter_ns() - t_all) / 1e9
        # reddedilen paket (replay) de ölçülsün
        rej = []
        for p in packets[: min(200, n)]:
            t0 = time.perf_counter_ns()
            await core.ingest(p, "mqtt")
            rej.append((time.perf_counter_ns() - t0) / 1000)
        await core.close()
    lat.sort()
    return {
        "n": n, "median_us": statistics.median(lat), "p95_us": lat[int(0.95 * (n - 1))],
        "msgs_per_s": n / total, "reject_replay_median_us": statistics.median(rej),
    }


# --- 5. Yerel işlemenin buluta giden veriye etkisi ---------------------------------------
def simulate_hour(seed: int = 42, seconds: int = 3600) -> list[tuple[str, int, dict]]:
    """CONTRACTS.md'deki gönderim sıklıklarıyla 1 saatlik gerçekçi (yavaş değişen) akış."""
    rng = random.Random(seed)
    t0 = 1_700_000_000 // 3600 * 3600 + 9 * 3600 - 3 * 3600   # TR saatiyle 09:00 (gündüz)
    s = {"t": 22.0, "h": 45.0, "m": 0, "on": 1, "b": 70, "p": 84.0, "o": 0, "bat": 87.0, "bpm": 72.0}
    out = []
    for sec in range(seconds):
        ts = t0 + sec
        s["t"] = min(26, max(19, s["t"] + rng.gauss(0, 0.02)))
        s["h"] = min(60, max(35, s["h"] + rng.gauss(0, 0.05)))
        s["p"] = 84 + rng.gauss(0, 0.6) if s["on"] else 0.0
        s["bpm"] = min(95, max(60, s["bpm"] + rng.gauss(0, 0.6)))
        if sec % 5 == 0:
            out.append(("th01", ts, {"t": round(s["t"], 1), "h": round(s["h"])}))
        changed_m = rng.random() < 0.01
        if changed_m:
            s["m"] ^= 1
        if changed_m or sec % 60 == 0:
            out.append(("mo01", ts, {"m": s["m"]}))
        changed_l = rng.random() < 0.001
        if changed_l:
            s["on"] ^= 1
        if changed_l or sec % 60 == 0:
            out.append(("lb01", ts, {"on": s["on"], "b": s["b"]}))
        if sec % 10 == 0:
            out.append(("pl01", ts, {"on": s["on"], "p": round(s["p"], 1)}))
        changed_d = rng.random() < 0.002
        if changed_d:
            s["o"] ^= 1
        if changed_d or sec % 30 == 0:
            s["bat"] = max(0, s["bat"] - 0.002)
            out.append(("dr01", ts, {"o": s["o"], "bat": round(s["bat"])}))
        if sec % 2 == 0:
            out.append(("hr01", ts, {"bpm": round(s["bpm"])}))
    return out


def _reading(dev: str, counter: int, ts: int, key: str, value: float) -> Reading:
    from common.devices import METRICS
    return Reading(id=f"{dev}:{counter}:{METRICS[key].name}", device_id=dev, ts=ts,
                   metric=METRICS[key].name, value=float(value), hash="0" * 64)


def bench_reduction(stream: list[tuple[str, int, dict]]) -> dict:
    proc = Processor()
    raw_readings: list[Reading] = []
    kept: list[Reading] = []
    aggs: list[Aggregate] = []
    alerts = 0
    per_device: dict[str, list[int]] = {}
    for counter, (dev, ts, payload) in enumerate(stream, start=1):
        out = proc.process(dev, counter, ts, payload)
        for k, v in payload.items():
            raw_readings.append(_reading(dev, counter, ts, k, v))
        for r in out.readings:
            r.hash = "0" * 64
        kept.extend(out.readings)
        aggs.extend(out.aggregates)
        alerts += len(out.alerts)
        pd = per_device.setdefault(dev, [0, 0])
        pd[0] += len(payload)
        pd[1] += len(out.readings)
    aggs.extend(proc.flush(stream[-1][1] + 120))

    def batch_bytes(readings, aggregates) -> int:
        """Uplink'in POST /ingest/batch gövdesi (10 sn'lik partiler, JSON)."""
        b = IngestBatch(edge_id="edge-01", sent_ts=0, readings=list(readings), aggregates=list(aggregates))
        return len(b.model_dump_json().encode())

    raw_b = batch_bytes(raw_readings, [])
    proc_b = batch_bytes(kept, aggs)
    return {
        "packets": len(stream),
        "raw_readings": len(raw_readings), "kept_readings": len(kept), "aggregates": len(aggs),
        "alerts": alerts,
        "reading_reduction_pct": 100 * (1 - len(kept) / len(raw_readings)),
        "raw_json_bytes": raw_b, "processed_json_bytes": proc_b,
        "bytes_reduction_pct": 100 * (1 - proc_b / raw_b),
        "per_device": {d: {"raw": v[0], "kept": v[1], "reduction_pct": 100 * (1 - v[1] / v[0])}
                       for d, v in per_device.items()},
    }


# --- rapor tablosu -----------------------------------------------------------------------
def to_markdown(r: dict) -> str:
    L = [f"# Benchmark sonuçları ({r['meta']['date']})", "",
         f"Ortam: {r['meta']['cpu']}, {r['meta']['python']}, {r['meta']['platform']}", ""]
    L += ["## Tablo 1. AEAD karşılaştırması (işlem başı medyan süre)", "",
          "| Algoritma | Veri (B) | Şifreleme (µs) | Çözme (µs) | Nonce (B) | Tag (B) |",
          "|---|---:|---:|---:|---:|---:|"]
    for x in r["aead"]:
        L.append(f"| {x['algorithm']} | {x['plaintext_bytes']} | {x['encrypt_us']:.1f} | "
                 f"{x['decrypt_us']:.1f} | {x['nonce_bytes']} | {x['tag_bytes']} |")
    L += ["", "## Tablo 2. Paket boyutu ve ek yük (zarf = 17 B AD + 4 B nonce parçası + veri + 16 B tag)", "",
          "| Cihaz | Protokol | Düz JSON (B) | Şifreli zarf (B) | Ek yük (B) | Ek yük / zarf |",
          "|---|---|---:|---:|---:|---:|"]
    for x in r["sizes"]:
        L.append(f"| {x['device']} | {x['protocol']} | {x['json_bytes']} | {x['envelope_bytes']} | "
                 f"{x['overhead_bytes']} | %{x['overhead_pct']:.0f} |")
    e, p, i = r["envelope"], r["process"], r["ingest"]
    L += ["", "## Tablo 3. Edge tarafı işlem süreleri", "",
          "| Adım | Medyan | Verim |", "|---|---:|---:|",
          f"| envelope.seal() (th01, Ascon şifreleme + JSON) | {e['seal']['median_us']:.0f} µs | {1e6/e['seal']['median_us']:.0f} paket/sn |",
          f"| envelope.open() (doğrula + çöz + JSON) | {e['open']['median_us']:.0f} µs | {1e6/e['open']['median_us']:.0f} paket/sn |",
          f"| Processor.process() (deadband, özet, kural, z-skoru) | {p['median_us']:.1f} µs | {p['msgs_per_s']:.0f} mesaj/sn |",
          f"| core.ingest() kabul (open + replay + process + SQLite) | {i['median_us']:.0f} µs (p95 {i['p95_us']:.0f}) | {i['msgs_per_s']:.0f} mesaj/sn |",
          f"| core.ingest() red (replay) | {i['reject_replay_median_us']:.0f} µs | |"]
    d = r["reduction"]
    L += ["", "## Tablo 4. Yerel işlemenin buluta giden veriye etkisi (1 saatlik simülasyon, 6 cihaz)", "",
          "| | Ham (işlemesiz) | process() sonrası | Azalma |", "|---|---:|---:|---:|",
          f"| Ölçüm satırı | {d['raw_readings']} | {d['kept_readings']} (+{d['aggregates']} dakika özeti) | %{d['reading_reduction_pct']:.0f} |",
          f"| /ingest/batch JSON | {d['raw_json_bytes']/1024:.0f} KiB | {d['processed_json_bytes']/1024:.0f} KiB | %{d['bytes_reduction_pct']:.0f} |",
          "", "| Cihaz | Ham ölçüm | Kalan | Azalma |", "|---|---:|---:|---:|"]
    for dev, v in d["per_device"].items():
        L.append(f"| {dev} | {v['raw']} | {v['kept']} | %{v['reduction_pct']:.0f} |")
    return "\n".join(L) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--out", type=Path, default=RESULTS)
    a = ap.parse_args(argv)
    n = 100 if a.quick else 1000
    cpu = platform.processor() or platform.machine()
    try:
        cpu = next(l.split(":", 1)[1].strip() for l in open("/proc/cpuinfo") if l.startswith("model name"))
    except (OSError, StopIteration):
        pass
    r = {"meta": {"date": time.strftime("%Y-%m-%d %H:%M"), "cpu": cpu,
                  "python": f"Python {platform.python_version()}", "platform": platform.system()}}
    print("AEAD...", file=sys.stderr); r["aead"] = bench_aead([16, 32, 64, 256, 1024], n)
    r["sizes"] = bench_sizes()
    print("zarf...", file=sys.stderr); r["envelope"] = bench_envelope(n)
    print("process...", file=sys.stderr); r["process"] = bench_process(n * 10)
    print("ingest...", file=sys.stderr); r["ingest"] = asyncio.run(_bench_ingest(n))
    print("azalma...", file=sys.stderr); r["reduction"] = bench_reduction(simulate_hour())
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "bench.json").write_text(json.dumps(r, indent=2, ensure_ascii=False), encoding="utf-8")
    (a.out / "bench.md").write_text(to_markdown(r), encoding="utf-8")
    print(to_markdown(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
