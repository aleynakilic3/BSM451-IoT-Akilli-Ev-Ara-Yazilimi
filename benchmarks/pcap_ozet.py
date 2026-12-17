"""#14 Wireshark yakalamalarının özeti (tshark ile).

Yakalama (Linux, repo kökünde broker + edge + simülatör çalışırken):

    sudo tcpdump -i lo -w mqtt.pcap 'tcp port 1883'      # MQTT
    sudo tcpdump -i lo -w http.pcap 'tcp port 8001'      # HTTP priz -> edge

Windows'ta Wireshark ile "Adapter for loopback traffic capture" arayüzünde
`tcp.port == 1883 || tcp.port == 8001` süzgeciyle aynı yakalama alınır.

Özet:

    python -m benchmarks.pcap_ozet mqtt.pcap http.pcap > benchmarks/results/pcap_ozet.md

Ne gösterir: MQTT paket türleri, telemetri PUBLISH boyutları, düz metin (JSON) sızıntısı
olup olmadığı, broker'ın iletme gecikmesi ve QoS 1 PUBACK gidiş-dönüş süresi,
HTTP priz isteklerinin gövdesi.
"""
from __future__ import annotations

import math
import statistics
import subprocess
import sys
from collections import Counter

MQTT_TYPES = {1: "CONNECT", 2: "CONNACK", 3: "PUBLISH", 4: "PUBACK", 8: "SUBSCRIBE",
              9: "SUBACK", 10: "UNSUBSCRIBE", 11: "UNSUBACK", 12: "PINGREQ", 13: "PINGRESP",
              14: "DISCONNECT"}
FIELDS = ["frame.number", "frame.time_relative", "tcp.stream", "tcp.srcport", "tcp.dstport",
          "mqtt.msgtype", "mqtt.msgid", "mqtt.topic", "mqtt.msg", "frame.len", "mqtt.username"]


def tshark(pcap: str, display_filter: str, fields: list[str]) -> list[list[str]]:
    cmd = ["tshark", "-r", pcap, "-Y", display_filter, "-T", "fields", "-E", "separator=\t",
           "-E", "occurrence=a", "-E", "aggregator=;"]
    for f in fields:
        cmd += ["-e", f]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    return [line.split("\t") for line in out.splitlines() if line]


def entropy(data: bytes) -> float:
    """Bayt başına Shannon entropisi (0..8). Şifreli veri 8'e yakın olur (kısa pakette daha düşük)."""
    if not data:
        return 0.0
    c = Counter(data)
    return -sum(n / len(data) * math.log2(n / len(data)) for n in c.values())


def mqtt_summary(pcap: str) -> list[str]:
    rows = []
    for r in tshark(pcap, "mqtt", FIELDS):
        r += [""] * (len(FIELDS) - len(r))
        # Bir TCP segmentinde birden çok MQTT mesajı olabilir: ';' ile ayrılmış
        types, ids = r[5].split(";"), r[6].split(";")
        topics, msgs = r[7].split(";"), r[8].split(";")
        pi = 0
        for k, t in enumerate(types):
            if not t:
                continue
            t = int(t)
            topic = msg = ""
            if t == 3:
                topic = topics[pi] if pi < len(topics) else ""
                msg = msgs[pi] if pi < len(msgs) else ""
                pi += 1
            rows.append({"no": int(r[0]), "t": float(r[1]), "stream": r[2], "src": int(r[3]),
                         "dst": int(r[4]), "type": t, "id": ids[k] if k < len(ids) else "",
                         "topic": topic, "msg": bytes.fromhex(msg) if msg else b"",
                         "len": int(r[9]), "user": r[10]})

    L = [f"## MQTT ({pcap})", "", "| Paket türü | Adet |", "|---|---:|"]
    for t, n in sorted(Counter(x["type"] for x in rows).items()):
        L.append(f"| {MQTT_TYPES.get(t, t)} | {n} |")

    stream_user = {x["stream"]: x["user"] for x in rows if x["type"] == 1}
    tel_in = [x for x in rows if x["type"] == 3 and x["dst"] == 1883 and x["topic"].endswith("/telemetry")]
    attack = [x for x in tel_in if stream_user.get(x["stream"]) == "attacker"]
    plain = [x for x in tel_in if x not in attack and x["msg"][:1] == b"{"]
    enc = [x for x in tel_in if x not in attack and x not in plain]
    L += ["", "### Cihazdan broker'a telemetri PUBLISH", "",
          "| Tür | Adet | MQTT yükü (B) | Çerçeve (B) | Bayt entropisi (bit/B) |", "|---|---:|---:|---:|---:|"]
    for name, grp in (("Şifreli zarf (Ascon)", enc), ("Düz JSON (--plaintext)", plain),
                      ("Saldırgan (attack.py)", attack)):
        if grp:
            L.append(f"| {name} | {len(grp)} | {statistics.median(len(x['msg']) for x in grp):.0f} | "
                     f"{statistics.median(x['len'] for x in grp):.0f} | "
                     f"{statistics.median(entropy(x['msg']) for x in grp):.2f} |")
    L += ["", "Entropi notu: n baytlık bir pakette ulaşılabilecek en yüksek değer log2(n) "
          "(54 B için 5,75). Şifreli zarf bu sınıra yakın, düz JSON çok altında."]
    if plain:
        L += ["", f"Düz metin örneği (çerçeve {plain[0]['no']}): `{plain[0]['msg'].decode(errors='replace')}`"]
    if enc:
        L += [f"Şifreli örnek (çerçeve {enc[0]['no']}): `{enc[0]['msg'].hex()}` "
              f"(ilk 5 bayt AD: sürüm 01 + cihaz `{enc[0]['msg'][1:5].decode()}`; değerler okunamaz)"]

    # Broker iletme gecikmesi: aynı yük cihaz->broker ve broker->edge yönünde
    fwd, by_payload = [], {}
    for x in rows:
        if x["type"] != 3 or not x["msg"]:
            continue
        if x["dst"] == 1883:
            by_payload.setdefault(x["msg"], x["t"])
        elif x["src"] == 1883 and x["msg"] in by_payload:
            fwd.append((x["t"] - by_payload.pop(x["msg"])) * 1e6)
    # QoS 1 gidiş-dönüş: cihazın PUBLISH'i -> broker'ın aynı akış ve msgid ile PUBACK'i
    pub = {(x["stream"], x["id"]): x["t"] for x in tel_in}
    rtt = [(x["t"] - pub[(x["stream"], x["id"])]) * 1e6 for x in rows
           if x["type"] == 4 and x["src"] == 1883 and (x["stream"], x["id"]) in pub]
    L += ["", "### Gecikme (yerel makine, loopback)", "", "| Ölçüm | Adet | Medyan (µs) | p95 (µs) |",
          "|---|---:|---:|---:|"]
    for name, v in (("Broker iletme (cihaz PUBLISH -> edge PUBLISH)", fwd),
                    ("QoS 1 gidiş-dönüş (PUBLISH -> PUBACK)", rtt)):
        if v:
            v = sorted(v)
            L.append(f"| {name} | {len(v)} | {statistics.median(v):.0f} | {v[int(0.95 * (len(v) - 1))]:.0f} |")

    users = sorted({x["user"] for x in rows if x["type"] == 1 and x["user"]})
    L += ["", f"CONNECT kullanıcıları: {', '.join(users)}. Not: 1883 portu TLS'siz olduğu için "
          "kullanıcı adı/parola Wireshark'ta açık görünür; veri gizliliğini uçtan uca Ascon sağlar, "
          "gerçek kurulumda 8883 (MQTT over TLS) önerilir."]
    return L


def http_summary(pcap: str) -> list[str]:
    reqs = tshark(pcap, "http.request", ["http.request.method", "http.request.uri",
                                         "http.content_type", "http.file_data"])
    resp = tshark(pcap, "http.response", ["http.response.code"])
    L = [f"## HTTP ({pcap})", "", "| İstek | Adet | Content-Type | Gövde (B) |", "|---|---:|---|---:|"]
    for (m, u), grp in sorted(Counter((r[0], r[1]) for r in reqs).items()):
        sample = next(r for r in reqs if (r[0], r[1]) == (m, u))
        body = sample[3] if len(sample) > 3 else ""
        ctype = sample[2] if len(sample) > 2 else ""
        L.append(f"| {m} {u} | {grp} | {ctype or '-'} | {len(bytes.fromhex(body.replace(':', ''))) if body else 0} |")
    L += ["", "Yanıt kodları: " + ", ".join(f"{c} x{n}" for c, n in Counter(r[0] for r in resp).items())]
    return L


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 1
    out = ["# Wireshark / tshark özeti", ""]
    for p in argv:
        is_http = bool(tshark(p, "http", ["frame.number"]))
        out += (http_summary(p) if is_http else mqtt_summary(p)) + [""]
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
