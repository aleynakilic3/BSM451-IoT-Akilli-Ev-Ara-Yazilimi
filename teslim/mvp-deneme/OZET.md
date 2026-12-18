# Yerel MVP denemesi (11.12.2026)

Kod: GitHub main, commit 7ceaf7c. Ortam: Linux, Mosquitto 2.0.18 (apt, Docker yerine), Python 3, requirements.txt.
Broker ayarı repodaki broker/mosquitto.conf + broker/acl; yalnızca dosya yolları yerel klasöre çevrildi (mosquitto-yerel.conf).
Geçici .env ve passwd repoya girmedi (.gitignore'da).

## Adımlar
1. `mosquitto -c mosquitto-yerel.conf` (kullanıcılar: edge, th01, mo01, lb01, attacker)
2. `python -m edge.main --db edge.db` → MQTT'ye `edge` olarak bağlandı, ev/+/+/telemetry|ack|status abone
3. `python -m devices.mqtt_simulator --device all --count 5 --interval 1 --seed 42`
4. `python -m edge.cli ozet` ve doğrudan SQLite sorgusu
5. Simülatör çalışırken `python -m devices.attack --device th01` (eski paket dahil)

## Sonuç
- 15 şifreli paketin 15'i edge'de çözüldü, tag doğrulandı, 30 ölçüm readings'e yazıldı (her biri SHA-256 hash'li). Simülatördeki değerlerle birebir aynı.
- Saldırı: 6 saldırının 6'sı reddedildi (replay 2, bad_tag 2, unknown_device 1, bad_format 1), security_events'e yazıldı; readings'e hiçbiri girmedi (th01: 26 beklenen = 26 görülen).
- Testler: 1277/1277 geçti.

## Notlar
- Canlı hatta deadband / anomali / dakika özeti yok: edge/core.py şimdilik readings_from_payload() kullanıyor (kodda "#10'da Processor.process() kullanılır" notu var). Bu yüzden aynı değerler (lb01 state 0,0,0) de kaydediliyor; aggregates tablosu boş.
- outbox boş: buluta aktarım (#8, edge/uplink) henüz yok.
- MQTT_ATTACKER_USER / MQTT_ATTACKER_PASSWORD ne .env.example'da ne CONTRACTS.md bölüm 4'te var.
- Mosquitto 2.0.18 acl/passwd dosyaları herkese okunur olduğu için uyarı veriyor ("future versions will refuse"); şimdilik çalışıyor.
