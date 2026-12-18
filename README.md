# IoT Akıllı Ev Ara Yazılımı (BSM-451)

Cihaz → (Ascon-AEAD128) → Edge → (HTTPS + JWT) → Bulut API (FastAPI + Supabase) → Panel (Streamlit)

## Kurulum (Windows, Python 3.12)
    py -3.12 -m venv .venv
    .venv\Scripts\Activate.ps1
    pip install -r requirements.txt
    copy .env.example .env   # değerleri doldur

## Klasörler
| Klasör | İçerik | Sahibi |
|---|---|---|
| common/ | crypto (ascon.py, envelope.py), models.py, devices.py | Gökçe |
| devices/ | MQTT / HTTP / BLE simülatörleri | Aleyna |
| edge/adapters, storage, uplink | protokol adaptörleri, SQLite, buluta aktarım | Gökçe |
| edge/processing | process(): filtre, özet, kurallar, anomali | Aleyna |
| cloud/api/ | FastAPI, JWT, SQLAlchemy | Gökçe |
| panel/ | Streamlit paneli | Aleyna |
| broker/ | mosquitto.conf, acl | Aleyna |
| tests/, docs/uml/, benchmarks/ | testler, UML, kıyaslama | ikisi |

Modüller arası sözleşme: CONTRACTS.md

## Uçtan uca çalıştırma (repo kökünden, her biri ayrı terminalde, .venv açık)
| # | Komut | Ne açılır |
|---|---|---|
| 1 | `docker compose up -d mosquitto` | MQTT broker, 127.0.0.1:1883 |
| 2 | `uvicorn cloud.api.main:app --port 8000` | Bulut API (yerelde; Render kullanıyorsanız atlayın, `.env`'de `API_BASE_URL` Render adresi olsun) |
| 3 | `python -m edge.main` | Edge: HTTP :8001, BLE UDP :47000, MQTT adaptörü, buluta aktarım |
| 4 | `python -m devices.mqtt_simulator` | th01, mo01, lb01 (komutlara ACK verir) |
| 5 | `python -m devices.http_plug` | pl01 (HTTP) |
| 6 | `python -m devices.ble_sensor` | dr01, hr01 (BLE / UDP) |
| 7 | `streamlit run panel/app.py` | Panel, http://localhost:8501 |

Demo adımları: sıcaklık alarmı için 4. terminali durdurup `python -m devices.mqtt_simulator --hot` ile yeniden
başlatın (yalnızca th01 ısınır). Nabız alarmı için 6. terminali `python -m devices.ble_sensor --high` ile yeniden
başlatın. Saldırı: `python -m devices.attack --check-api`. Komutlar paneldeki Komutlar sayfasından verilir.

## Sunumda çalıştırma (adım adım)

17.12.2026'da bu sırayla baştan sona denendi: 6 cihazın verisi edge'de çözüldü, buluta aktarıldı, panelde göründü; saldırı scriptinin 6 saldırısının 6'sı reddedildi.
Her komut **repo kökünde, `.venv` açıkken**, ayrı bir PowerShell penceresinde çalışır.

**0. Bir kez hazırlık**
- `pip install -r requirements.txt`
- `copy .env.example .env`, sonra `python -m common.devices` çıktısındaki `KEY_...` satırlarını `.env`'ye yapıştır.
- `.env`'de parolaları doldur: `MQTT_EDGE_PASSWORD`, `MQTT_PASS_TH01/MO01/LB01`, `MQTT_ATTACKER_PASSWORD`, `EDGE_SECRET`, `JWT_SECRET` (en az 32 karakter), `PANEL_PASSWORD`.
  Yerel denemede `API_BASE_URL=http://localhost:8000` kalsın ve `DATABASE_URL` satırını boşalt (bulut API yerel `cloud.db` kullanır).
- Broker parolaları: `broker/README.md`'deki `mosquitto_passwd` komutları (edge, th01, mo01, lb01, attacker; `.env`'deki parolalarla aynı).

**1. Broker:** `docker compose up -d mosquitto`

**2. Bulut API:** `uvicorn cloud.api.main:app --port 8000` (kontrol: http://localhost:8000/docs)

**3. Edge:** `python -m edge.main` (kontrol: http://localhost:8001/health)

**4. Panel:** `streamlit run panel/app.py`, tarayıcıda `PANEL_USER` / `PANEL_PASSWORD` ile giriş.

**5. Cihazlar** (her biri ayrı pencerede; `--count 0` sürekli gönderir, Ctrl+C durdurur):
- `python -m devices.mqtt_simulator --hot` (th01, mo01, lb01 birlikte; `--hot` yalnızca th01'i 30 °C üstüne çıkarır, kritik alarm)
- `python -m devices.http_plug --count 0`
- `python -m devices.ble_sensor --device all --count 0 --flip 20 --high` (`--high`: nabız alarmı)


**6. Saldırı demosu** (th01 çalışırken): `python -m devices.attack --device th01 --check-api`
Beklenen: replay 2, bad_tag 2, unknown_device 1, bad_format 1; panelde Güvenlik olayları sayfasında görünür. Eski paket saldırısı için ~60 sn bekler (`--skip-old` ile atlanır).

**7. Komut demosu:** panelde Komutlar > `pl01 power 0` → birkaç sn içinde "onaylandı". MQTT cihazları da komutlara ACK verir (ör. `lb01 power 1`). Çalışmayan bir cihaza verilen komut 30 sn sonra "başarısız (zaman aşımı)" olur.

**Canlı bulut ile:** `.env`'de `API_BASE_URL=https://iot-akilli-ev-api.onrender.com`, `EDGE_SECRET` Render'dakiyle aynı olmalı. Render ücretsiz sürümü uykudan ~1 dk'da uyanır: sunumdan önce `/health` adresini tarayıcıda bir kez aç.
