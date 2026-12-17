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
