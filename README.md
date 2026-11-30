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
| common/ | crypto (ascon.py, envelope.py), models.py, settings.py | Gökçe |
| devices/ | MQTT / HTTP / BLE simülatörleri | Aleyna |
| edge/adapters, storage, uplink | protokol adaptörleri, SQLite, buluta aktarım | Gökçe |
| edge/processing | process(): filtre, özet, kurallar, anomali | Aleyna |
| cloud/api/ | FastAPI, JWT, SQLAlchemy | Gökçe |
| panel/ | Streamlit paneli | Aleyna |
| broker/ | mosquitto.conf, acl | Aleyna |
| tests/, docs/uml/, benchmarks/ | testler, UML, kıyaslama | ikisi |

Modüller arası sözleşme: CONTRACTS.md