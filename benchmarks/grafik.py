"""bench.json'dan rapora konacak grafikler (PNG). matplotlib gerekir (pip install matplotlib).

    python -m benchmarks.grafik            # benchmarks/results/*.png
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

RESULTS = Path(__file__).with_name("results")
C1, C2, C3 = "#257de0", "#f47230", "#00b894"     # sabit kategorik sıra
TEXT, MUTED, GRID = "#191919", "#666666", "#e6e6e6"


def _style(ax, title: str, ylabel: str) -> None:
    ax.set_title(title, loc="left", fontsize=12, color=TEXT, pad=12)
    ax.set_ylabel(ylabel, color=MUTED)
    ax.tick_params(colors=MUTED, length=0)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for s in ("top", "right", "left"):
        ax.spines[s].set_visible(False)
    ax.spines["bottom"].set_color("#bbbbbb")


def aead(r: dict, out: Path) -> None:
    sizes = sorted({x["plaintext_bytes"] for x in r["aead"]})
    fig, ax = plt.subplots(figsize=(8, 4.5), dpi=200)
    for name, color in zip(dict.fromkeys(x["algorithm"] for x in r["aead"]), (C1, C2, C3)):
        ys = [next(x["encrypt_us"] for x in r["aead"] if x["algorithm"] == name and x["plaintext_bytes"] == s)
              for s in sizes]
        ax.plot(sizes, ys, color=color, linewidth=2, marker="o", markersize=6, label=name)
        ax.annotate(f"{ys[-1]:.1f} µs" if ys[-1] < 10 else f"{ys[-1]:.0f} µs", (sizes[-1], ys[-1]),
                    textcoords="offset points", xytext=(8, -3), fontsize=9, color=TEXT)
    ax.set_xscale("log", base=2)
    ax.set_yscale("log")
    ax.set_xticks(sizes, [str(s) for s in sizes])
    ax.set_xlabel("Şifrelenen veri (bayt)", color=MUTED)
    ax.set_xlim(right=sizes[-1] * 2.2)
    _style(ax, "Şifreleme süresi (işlem başı medyan, logaritmik ölçek)", "µs")
    ax.legend(frameon=False, fontsize=9, loc="center right", bbox_to_anchor=(1, 0.62))
    fig.text(0.01, 0.01, "Ascon saf Python (repo), AES-GCM ve ChaCha20 OpenSSL (C). Fark büyük ölçüde uygulama dilinden gelir.",
             fontsize=8, color=MUTED)
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    fig.savefig(out / "grafik_aead_sure.png")
    plt.close(fig)


def sizes(r: dict, out: Path) -> None:
    rows = r["sizes"]
    devs = [x["device"] for x in rows]
    js = [x["json_bytes"] for x in rows]
    ov = [x["overhead_bytes"] for x in rows]
    fig, ax = plt.subplots(figsize=(8, 4.2), dpi=200)
    ax.bar(devs, js, width=0.55, color=C1, label="Düz JSON (ölçüm)", edgecolor="white", linewidth=2)
    ax.bar(devs, ov, width=0.55, bottom=js, color=C2, label="Zarf ek yükü (başlık + nonce + tag = 37 B)",
           edgecolor="white", linewidth=2)
    for i, x in enumerate(rows):
        ax.text(i, x["envelope_bytes"] + 1, f"{x['envelope_bytes']} B", ha="center", fontsize=9, color=TEXT)
    _style(ax, "Cihaz başına şifreli paket boyutu (MQTT/HTTP/BLE yükü)", "bayt")
    ax.set_ylim(0, max(x["envelope_bytes"] for x in rows) * 1.25)
    ax.legend(frameon=False, fontsize=9, loc="upper right", ncol=2)
    fig.tight_layout()
    fig.savefig(out / "grafik_paket_boyutu.png")
    plt.close(fig)


def reduction(r: dict, out: Path) -> None:
    d = r["reduction"]["per_device"]
    devs = list(d)
    xs = range(len(devs))
    fig, ax = plt.subplots(figsize=(8, 4.2), dpi=200)
    w = 0.38
    ax.bar([x - w / 2 for x in xs], [d[k]["raw"] for k in devs], width=w, color=C1,
           label="Ham ölçüm (işlemesiz)", edgecolor="white", linewidth=2)
    ax.bar([x + w / 2 for x in xs], [d[k]["kept"] for k in devs], width=w, color=C2,
           label="process() sonrası buluta giden", edgecolor="white", linewidth=2)
    for x, k in zip(xs, devs):
        ax.text(x + w / 2, d[k]["kept"] + 25, f"-%{d[k]['reduction_pct']:.0f}", ha="center", fontsize=9, color=TEXT)
    ax.set_xticks(list(xs), devs)
    tot = r["reduction"]
    _style(ax, f"1 saatte ölçüm satırı: {tot['raw_readings']} → {tot['kept_readings']} "
               f"(-%{tot['reading_reduction_pct']:.0f}), JSON -%{tot['bytes_reduction_pct']:.0f}", "ölçüm sayısı")
    ax.legend(frameon=False, fontsize=9, loc="upper left")
    fig.text(0.01, 0.01, "Simüle edilmiş 1 saatlik akış (CONTRACTS.md gönderim sıklıkları). Dakika özetleri (avg/min/max) ayrıca gönderilir.",
             fontsize=8, color=MUTED)
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    fig.savefig(out / "grafik_trafik_azalma.png")
    plt.close(fig)


def main(argv: list[str] | None = None) -> int:
    out = Path(argv[0]) if argv else RESULTS
    r = json.loads((out / "bench.json").read_text(encoding="utf-8"))
    plt.rcParams["font.family"] = "DejaVu Sans"
    aead(r, out)
    sizes(r, out)
    reduction(r, out)
    print(f"grafikler: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
