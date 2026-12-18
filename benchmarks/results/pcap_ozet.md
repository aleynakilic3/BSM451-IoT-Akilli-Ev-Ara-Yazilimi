# Wireshark / tshark özeti

## MQTT (mqtt.pcap)

| Paket türü | Adet |
|---|---:|
| CONNECT | 7 |
| CONNACK | 7 |
| PUBLISH | 179 |
| PUBACK | 179 |
| SUBSCRIBE | 2 |
| SUBACK | 2 |
| UNSUBSCRIBE | 1 |
| UNSUBACK | 1 |
| PINGREQ | 7 |
| PINGRESP | 7 |
| DISCONNECT | 6 |

### Cihazdan broker'a telemetri PUBLISH

| Tür | Adet | MQTT yükü (B) | Çerçeve (B) | Bayt entropisi (bit/B) |
|---|---:|---:|---:|---:|
| Şifreli zarf (Ascon) | 70 | 54 | 149 | 5.49 |
| Düz JSON (--plaintext) | 3 | 20 | 115 | 3.48 |
| Saldırgan (attack.py) | 6 | 54 | 149 | 5.48 |

Entropi notu: n baytlık bir pakette ulaşılabilecek en yüksek değer log2(n) (54 B için 5,75). Şifreli zarf bu sınıra yakın, düz JSON çok altında.

Düz metin örneği (çerçeve 258): `{"t": 21.6, "h": 43}`
Şifreli örnek (çerçeve 18): `0174683031000001a283e7d9bf6b23d0db63e79c54c639ca65e09adb91f643cbed86d90ec526394c39aa35ced0a95467bb4ef939571e` (ilk 5 bayt AD: sürüm 01 + cihaz `th01`; değerler okunamaz)

### Gecikme (yerel makine, loopback)

| Ölçüm | Adet | Medyan (µs) | p95 (µs) |
|---|---:|---:|---:|
| Broker iletme (cihaz PUBLISH -> edge PUBLISH) | 89 | 112 | 248 |
| QoS 1 gidiş-dönüş (PUBLISH -> PUBACK) | 79 | 136 | 260 |

CONNECT kullanıcıları: attacker, edge, lb01, mo01, th01. Not: 1883 portu TLS'siz olduğu için kullanıcı adı/parola Wireshark'ta açık görünür; veri gizliliğini uçtan uca Ascon sağlar, gerçek kurulumda 8883 (MQTT over TLS) önerilir.

## HTTP (http.pcap)

| İstek | Adet | Content-Type | Gövde (B) |
|---|---:|---|---:|
| GET /cmd/pl01 | 3 | - | 0 |
| POST /ingest/http | 5 | application/octet-stream | 54 |

Yanıt kodları: 204 x8

