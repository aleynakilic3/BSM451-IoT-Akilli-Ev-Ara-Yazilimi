# #20 Kurulum testi: uçtan uca sonuç (17.12.2026)

Kod: GitHub main `a239037` (Gökçe'nin #8 ve #10'u dahil). Ortam: Linux, Python 3.13, Mosquitto 2.0.18 (apt, Docker yerine; repodaki `broker/mosquitto.conf` + `broker/acl`, yalnız dosya yolları değişti), bulut API yerelde SQLite ile.
Testler: **1329/1329 geçti** (pytest, 8,4 sn).

## Komut sırası (doğrulandı)
1. `mosquitto -c mosq.conf` (kullanıcılar: edge, th01, mo01, lb01, attacker)
2. `uvicorn cloud.api.main:app --port 8000`
3. `python -m edge.main` (MQTT + HTTP :8001 + BLE UDP :47000 + buluta aktarım her 10 sn)
4. `streamlit run panel/app.py`
5. Cihazlar: `devices.mqtt_simulator` (th01 `--hot`, mo01, lb01), `devices.http_plug`, `devices.ble_sensor --device all --high`
6. `python -m devices.attack --device th01 --check-api`
7. Panel/API'den komut: `pl01 power 0` ve `lb01 power 1`

Sunum için ayrıntılı adımlar: repo README'sindeki "Sunumda çalıştırma" bölümü.

## Sonuçlar
| | 1. koşu | 2. koşu (ekran görüntüleri) |
|---|---|---|
| Edge'de kabul edilen şifreli paket (6 cihaz, 3 protokol) | 427 | 632 |
| Edge `readings` (deadband sonrası) | 364 | 459 |
| Buluttaki `readings` | 364 (birebir) | 451 (son 10 sn'lik parti yolda) |
| Dakika özeti (`aggregates`) edge / bulut | 46 / 46 | 26 / 21 (son parti yolda) |
| Alarm (`alerts`) edge / bulut | 12 / 12 | 12 / 12 |
| Güvenlik olayı edge / bulut | 6 / 6 | 6 / 6 |

- 2. koşudaki sayılar simülatörler çalışırken farklı anlarda alındı; tutarlılık için 1. koşunun sayılarını kullanın.
- Alarm türleri: `temp_high` (kritik, 32,9 °C), `hr_high` (nabız 130), `offline` (simülatör bitince), `anomaly` (priz gücü z-skoru; priz kapatılınca 0 W da anomali sayıldı).
- Saldırı (canlı kip): 6 saldırının 6'sı reddedildi: replay 2, bad_tag 2, unknown_device 1, bad_format 1. `readings`'e sızma yok; olaylar buluta aktarıldı, `--check-api` buluttan doğruladı, panelde görünüyor.
- Komutlar: `pl01 power 0` bulut → edge → HTTP priz → ACK, ~3 sn'de "onaylandı"; priz 0 W'a düştü. `lb01` komutu 30 sn sonra "başarısız (zaman aşımı)": MQTT simülatörleri komut dinlemiyor (beklenen davranış).
- Panel: 5 sayfa hatasız açıldı (Genel bakış 6/6 çevrimiçi, Ölçümler grafikleri, Alarmlar, Komutlar, Güvenlik olayları).
- Canlı Render API (https://iot-akilli-ev-api.onrender.com): uykudan ~45 sn'de uyandı; `/health` → `{"status":"ok"}`, token'sız `/devices` → "token yok" (401), `/openapi.json` main'deki uç noktalarla aynı. Girişli okuma, parola gerektiği için denenmedi.

## Bulunan ve düzeltilen küçük sorunlar (onay bekliyor)
1. `requirements.txt`'te `python-dotenv` yok; temiz kurulumda edge, bulut API ve panel `ModuleNotFoundError` verir.
2. `MQTT_ATTACKER_USER/PASSWORD` `.env.example` ve CONTRACTS bölüm 4'te yoktu.
3. `broker/README.md` attacker kullanıcısına parola oluşturmuyordu (saldırı canlı kipi broker'a bağlanamaz).
4. Panel Ölçümler grafiğinde saat ekseni 12 saatlikti (17:10 "05:10" görünüyordu); 24 saat yapıldı.
