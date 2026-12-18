# CONTRACTS.md · Modüller arası sözleşme

Bu dosya, modüllerin birbirleriyle **nasıl konuştuğunu** tek yerde tanımlar. Kendi modülünü yazan kişi
başkasının koduna bakmak zorunda kalmamalı: bu dosya + kendi dosyası yeterli olmalı.
Yapay zekâdan yardım alırken bu dosyayı ve kendi dosyanı ver.

- **Sözleşme değişikliği iki kişinin onayıyla yapılır.** Bir dosyan başkasının koduna dokunmak
  zorunda kalıyorsa sınır yanlış çizilmiştir: Gökçe bu dosyayı düzeltir.
- Kodda karşılığı olan kısımlar: `common/devices.py` (cihaz defteri), `common/models.py` (veri şeması),
  `common/crypto/envelope.py` (şifreli zarf), `cloud/mock_api.py` (mock API). Bu dosya ile kod çelişirse
  söyleyin; ikisi birlikte düzeltilir.

## İçindekiler
1. Genel kurallar
2. Cihazlar ve gönderdikleri veri
3. Şifreli zarf ve sayaç kuralları
4. Anahtarlar ve ortam değişkenleri (provisioning)
5. MQTT (#4, #5)
6. HTTP priz (#11)
7. BLE simülasyonu (#19)
8. Komutlar ve ACK (#5, #10, #11)
9. Edge adaptör arayüzü (#6, #11, #19)
10. İşleme modülü `Processor` (#7)
11. Veri şeması
12. Bulut API ve mock API (#8, #9)
13. Saldırı scripti için beklenen sonuçlar (#12)

---

## 1. Genel kurallar

| Konu | Kural |
|---|---|
| Dil | Python 3.12, paketler `requirements.txt`'teki sabit sürümler |
| Zaman | Her yerde **Unix zamanı, saniye, UTC, `int`** (`int(time.time())`). Yalnızca panel ekranda Türkiye saatine (UTC+3) çevirir. Saat dilimi için `zoneinfo` değil `timezone(timedelta(hours=3))` kullanın (Windows'ta `zoneinfo` ek paket ister). |
| Cihaz kimliği | Tam **4 ASCII karakter**: `th01`, `mo01`, `lb01`, `pl01`, `dr01`, `hr01` |
| Çalıştırma | Her şey repo kökünden: `python -m devices.mqtt_simulator`, `python -m pytest -q` |
| İçe aktarma | `from common.crypto import envelope` → `envelope.seal(...)`, `envelope.open(...)`. **`from common.crypto.envelope import open` yazmayın**, Python'un dosya açan `open()`'ını ezer. |
| Gizli bilgiler | Anahtar ve parolalar yalnızca `.env`'de. Koda ve Git'e girmez. |

### Dosyalar ve sahipleri

| Dosya | Sahibi | İş |
|---|---|---|
| `common/crypto/*`, `common/devices.py`, `common/models.py`, `CONTRACTS.md` | Gökçe | #2, #3 |
| `cloud/mock_api.py` | Gökçe | #3 |
| `broker/mosquitto.conf`, `broker/acl`, `compose.yaml` (broker kısmı) | Aleyna | #4 |
| `devices/mqtt_simulator.py` (th01, mo01, lb01) | Aleyna | #5 |
| `edge/core.py`, `edge/main.py`, `edge/adapters/mqtt_adapter.py`, `edge/storage/*` | Gökçe | #6 |
| `edge/processing/processor.py` + `tests/test_processor.py` | Aleyna | #7 |
| `cloud/api/*`, `edge/uplink/*` | Gökçe | #8 |
| `panel/app.py`, `panel/pages/*` | Aleyna | #9 |
| `devices/http_plug.py`, `edge/adapters/http_adapter.py` | Aleyna | #11 |
| `devices/attack.py` | Aleyna | #12 |
| `devices/ble_sensor.py`, `edge/adapters/ble_adapter.py` | Aleyna | #19 |

---

## 2. Cihazlar ve gönderdikleri veri

Kodda: `common/devices.py` → `DEVICES` ve `METRICS`. Değerleri elle kopyalamayın, oradan okuyun.

| id | Cihaz | Oda | Protokol | Payload (şifreli JSON) | Ne zaman gönderir | Komutlar |
|---|---|---|---|---|---|---|
| `th01` | Sıcaklık/nem sensörü | salon | MQTT | `{"t": 23.4, "h": 41}` | her 5 sn (komutla değişir) | `period` 1..3600 sn |
| `mo01` | Hareket sensörü | koridor | MQTT | `{"m": 1}` | hareket değişince + her 60 sn | `enable` 0/1 |
| `lb01` | Akıllı ampul | salon | MQTT | `{"on": 1, "b": 70}` | durum değişince + her 60 sn | `power` 0/1, `brightness` 0..100 |
| `pl01` | Akıllı priz | mutfak | HTTP | `{"on": 1, "p": 84.5}` | her 10 sn | `power` 0/1 |
| `dr01` | Kapı kontak sensörü | giris | BLE (UDP) | `{"o": 0, "bat": 87}` | kapı değişince + her 30 sn | — |
| `hr01` | Nabız bilekliği | yatak | BLE (UDP) | `{"bpm": 72}` | her 2 sn | — |

### Payload anahtarları (`METRICS`)

| Anahtar | Metrik adı (veritabanında) | Birim | Geçerli aralık | Deadband | Z-skoru |
|---|---|---|---|---|---|
| `t` | `temperature` | °C | -40 .. 85 | 0.1 | evet |
| `h` | `humidity` | % | 0 .. 100 | 1 | evet |
| `m` | `motion` | 0/1 | 0 .. 1 | 0 | hayır |
| `on` | `state` | 0/1 | 0 .. 1 | 0 | hayır |
| `b` | `brightness` | % | 0 .. 100 | 0 | hayır |
| `p` | `power` | W | 0 .. 3500 | 1 | evet |
| `o` | `door` | 0/1 (1 = açık) | 0 .. 1 | 0 | hayır |
| `bat` | `battery` | % | 0 .. 100 | 1 | hayır |
| `bpm` | `heart_rate` | bpm | 30 .. 220 | 1 | evet |

- Değerler sayı olur (`int` ya da `float`). 0/1 alanlarında `true/false` değil `0/1` gönderin.
- Gerçekçi veri: sıcaklık gün içinde yavaş değişsin (ör. `22 + 3*sin(...)` + küçük gürültü), nabız 60–90 arası.
  Demo için sıcaklığı 30 °C'nin üstüne çıkaracak bir yol olsun (ör. komut satırı seçeneği `--hot`).

---

## 3. Şifreli zarf ve sayaç kuralları

Kodda: `common/crypto/envelope.py` (#2). Tüm protokoller **aynı zarfı** taşır.

```
| ver(1) | cihaz_id(4) | sayaç(8) | zaman(4) | nonce_rnd(4) | şifreli JSON(n) | tag(16) |
 \__________ associated data, 17 bayt ________/
```
Ek yük 37 bayt. `{"t":23.4,"h":41}` (17 bayt) → 54 baytlık paket.

```python
from common.crypto import envelope
from common.devices import device_key

key = device_key("th01")                                    # 16 bayt, .env'den
paket = envelope.seal(key, "th01", sayac, {"t": 23.4, "h": 41})   # -> bytes
baslik, veri = envelope.open(key, paket)                   # -> (Header, dict)
# baslik.device_id, baslik.counter, baslik.timestamp
# Hata: envelope.EnvelopeAuthError (yanlış anahtar / değiştirilmiş), envelope.EnvelopeFormatError (bozuk)
```

### Sayaç kuralları (nonce asla tekrar etmemeli)

| Yön | Kim artırır | Başlangıç | Kural |
|---|---|---|---|
| Cihaz → edge (telemetri **ve** ACK) | cihaz | `int(time.time() * 1000)` | her pakette `+1`; telemetri ve ACK **aynı** sayacı paylaşır |
| Edge → cihaz (komut) | edge | `CMD_COUNTER_BASE + int(time.time() * 1000)` | her komutta `+1`. `CMD_COUNTER_BASE = 2**63` (en üst bit 1) |

- Başlangıcı milisaniye zamanından almak, program yeniden başlayınca sayacın **geri gitmemesini** dosya
  tutmadan garanti eder.
- Komut sayacının en üst biti 1 olduğu için iki yönün nonce'ları hiçbir zaman çakışmaz (aynı anahtar kullanılıyor).

### Kabul kuralları (alan taraf uygular)

Bir paket ancak şu sırayla hepsinden geçerse kabul edilir:
1. `parse_header()` hata vermez (değilse **bad_format**)
2. `cihaz_id` kayıtlı (değilse **unknown_device**)
3. `open()` tag'i doğrular (değilse **bad_tag**)
4. `sayaç > son_kabul_edilen_sayaç` **ve** `|şimdi - zaman| <= 60` sn (değilse **replay**)
5. Kabul edilince `son_kabul_edilen_sayaç = sayaç` olur. (Tag doğrulanmadan sayaç güncellenmez.)

Edge bunu cihazdan gelen her pakete uygular (#6). **Cihaz simülatörleri de gelen komutlara uygular** (#5, #11):
komutta ayrıca `sayaç >= CMD_COUNTER_BASE` olmalıdır. Sabitler: `REPLAY_WINDOW_SEC = 60`.

---

## 4. Anahtarlar ve ortam değişkenleri (provisioning)

Her cihazın 16 baytlık **kendine özel** anahtarı vardır. Cihaz ve edge aynı anahtarı bilir.

1. Anahtar üret: `python -m common.devices` → 6 satır `KEY_TH01=...` basar.
2. Bu satırları `.env`'ye yapıştır. Aynı makinede çalışan simülatör ve edge aynı `.env`'yi okur.
   İki bilgisayarda çalışacaksanız **aynı satırları** ikinizin `.env`'sine koyun.
3. Kodda: `device_key("th01")` (`common.devices`) → `bytes`. Satır yoksa anlaşılır bir `KeyError` verir.

| Değişken | Örnek | Kim okur |
|---|---|---|
| `KEY_TH01` … `KEY_HR01` | 32 hex karakter | cihaz simülatörü, edge |
| `MQTT_HOST`, `MQTT_PORT` | `localhost`, `1883` | MQTT simülatörleri, edge |
| `MQTT_PASS_TH01`, `MQTT_PASS_MO01`, `MQTT_PASS_LB01` | parola | MQTT simülatörleri (kullanıcı adı = cihaz id) |
| `MQTT_EDGE_USER`, `MQTT_EDGE_PASSWORD` | `edge`, parola | edge |
| `MQTT_ATTACKER_USER`, `MQTT_ATTACKER_PASSWORD` | `attacker`, parola | saldırı scripti canlı kip (`devices/attack.py`, yalnız demo) |
| `EDGE_ID`, `EDGE_SECRET` | `edge-01`, uzun rastgele metin | edge, bulut API |
| `EDGE_HTTP_URL` | `http://localhost:8001` | HTTP priz simülatörü |
| `EDGE_HTTP_PORT` | `8001` | edge |
| `BLE_UDP_HOST`, `BLE_UDP_PORT` | `255.255.255.255`, `47000` | BLE simülatörü (Windows'ta tek makinede `127.0.0.1` kullanın) |
| `API_BASE_URL` | `http://localhost:8000` | panel, edge |
| `JWT_SECRET`, `JWT_TTL_MIN` | uzun rastgele metin, `15` | bulut API (mock da okur) |
| `PANEL_USER`, `PANEL_PASSWORD` | `admin`, parola | panel girişi (mock'ta boşsa `admin`/`admin`) |
| `DATABASE_URL` | Supabase session pooler | yalnızca bulut API |

`.env` okumak için `common.devices` içe aktarılınca `.env` otomatik yüklenir; başka yerde
`from dotenv import load_dotenv; load_dotenv()` yeterli.

---

## 5. MQTT (#4 broker, #5 simülatörler, #6 edge)

**Topic biçimi:** `ev/<oda>/<cihaz_id>/<kanal>` → kodda `common.devices.topic("th01", "telemetry")`.

| Topic | Yön | İçerik | QoS | retain |
|---|---|---|---|---|
| `ev/salon/th01/telemetry` | cihaz → edge | şifreli zarf (bytes) | 1 | hayır |
| `ev/salon/th01/status` | cihaz → edge | düz metin `online` / `offline` | 1 | **evet** |
| `ev/salon/th01/cmd` | edge → cihaz | şifreli zarf (komut) | 1 | hayır |
| `ev/salon/th01/ack` | cihaz → edge | şifreli zarf (ACK) | 1 | hayır |

Simülatör bağlanma kuralları (paho-mqtt **2.x**):

```python
import paho.mqtt.client as mqtt
c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="th01")
c.username_pw_set("th01", os.environ["MQTT_PASS_TH01"])
c.will_set(topic("th01", "status"), "offline", qos=1, retain=True)   # bağlantı koparsa broker yayınlar
c.connect(os.getenv("MQTT_HOST", "localhost"), int(os.getenv("MQTT_PORT", 1883)))
c.loop_start()
c.publish(topic("th01", "status"), "online", qos=1, retain=True)
c.publish(topic("th01", "telemetry"), paket, qos=1)               # paket = envelope.seal(...)
```
Komut alan cihazlar (`th01`, `mo01`, `lb01`) `cmd` topic'ine abone olur (bkz. bölüm 8).
`status` şifrelenmez: Last Will mesajı bağlanırken bir kez hazırlanır, şifreli olsaydı zamanı eskirdi.

**Broker (#4) önerilen ayarlar:** `allow_anonymous false`, `password_file`, `acl_file`.

```
# broker/acl
# cihazlar: kullanıcı adı = cihaz id (%u). pattern satırları herkese uygulanır, en üstte dursun.
pattern write ev/+/%u/telemetry
pattern write ev/+/%u/status
pattern write ev/+/%u/ack
pattern read ev/+/%u/cmd

user edge
topic read ev/+/+/telemetry
topic read ev/+/+/status
topic read ev/+/+/ack
topic write ev/+/+/cmd

# yalnızca saldırı demosu (#12) için: broker'ı ele geçirmiş saldırgan
user attacker
topic read ev/#
topic write ev/#
```
Edge'in MQTT istemci kimliği `EDGE_ID` (`edge-01`).

---

## 6. HTTP priz (#11)

Priz (`pl01`) edge'in HTTP ucuyla konuşur. Edge HTTP sunucusu: `EDGE_HTTP_URL` (varsayılan `http://localhost:8001`).
Gövde **ham zarf baytları**dır, JSON değil: `Content-Type: application/octet-stream`.

| Yöntem ve yol | Gövde | Yanıt |
|---|---|---|
| `POST /ingest/http` | telemetri zarfı | bkz. kod tablosu |
| `POST /ack/http` | ACK zarfı | bkz. kod tablosu |
| `GET /cmd/{device_id}` | — | `200` + komut zarfı (`application/octet-stream`) ya da `204` (bekleyen komut yok) |

| `ingest()` sonucu | HTTP kodu |
|---|---|
| `ok` | `204 No Content` |
| `bad_format` | `400` |
| `bad_tag` | `401` |
| `unknown_device` | `404` |
| `replay` | `409` |

- Gövde 1024 bayttan büyükse `413`.
- Priz her 10 sn'de telemetri POST eder, her **2 sn**'de `GET /cmd/pl01` ile komut sorar.
- `GET /cmd` her çağrıda **en fazla bir** komut döndürür ve o komut kuyruktan çıkar.

```python
import httpx
r = httpx.post(f"{EDGE}/ingest/http", content=paket,
               headers={"Content-Type": "application/octet-stream"}, timeout=5)
r = httpx.get(f"{EDGE}/cmd/pl01", timeout=5)
if r.status_code == 200:
    baslik, komut = envelope.open(key, r.content)   # sonra bölüm 3'teki kabul kurallarını uygula
```

---

## 7. BLE simülasyonu (#19, zaman kalırsa)

BLE yayın paketi (advertisement) UDP ile taklit edilir: `BLE_UDP_HOST:BLE_UDP_PORT` (varsayılan
`255.255.255.255:47000`, soket `SO_BROADCAST` ile). Datagram, gerçek BLE'deki gibi
**uzunluk–tip–veri** (AD structure) dizisidir:

```
02 01 06                      -> Flags (uzunluk 2, tip 0x01, değer 0x06)
L  FF FF FF <zarf baytları>   -> Manufacturer Specific Data: tip 0xFF, şirket kimliği 0xFFFF (little-endian)
                                 L = 3 + len(zarf)   (tip 1 + şirket 2 + zarf)
```
- `BLE_COMPANY_ID = 0xFFFF` (Bluetooth SIG'in test için ayırdığı kimlik).
- Zarf en az 37 bayt olduğu için klasik BLE'nin 31 baytına sığmaz; BLE 5 genişletilmiş yayın (255 bayta kadar)
  varsayılır. Raporda bu belirtilir.
- Edge tarafı (`edge/adapters/ble_adapter.py`): `parse_adv(datagram: bytes) -> bytes | None` AD yapılarını
  dolaşır, tipi `0xFF` ve şirket kimliği `FF FF` olanın kalanını (zarfı) döndürür; yoksa `None`.
  Sonra `await core.ingest(zarf, "ble")` (bölüm 9).
- BLE cihazları komut almaz, ACK yoktur.

---

## 8. Komutlar ve ACK

**Akış:** panel `POST /commands` → bulut (`pending`) → edge her 2 sn'de bekleyenleri çeker → cihazın anahtarıyla
şifreler, MQTT `cmd` topic'ine yayınlar ya da HTTP kuyruğuna koyar (`sent`) → cihaz uygular ve ACK gönderir →
edge ACK'yı çözer (`acked` ya da `failed`) → panel görür. 30 sn içinde ACK gelmezse `failed`, `detail="zaman aşımı"`.

| Mesaj | Şifreli JSON | Sayaç |
|---|---|---|
| Komut (edge → cihaz) | `{"id": 17, "c": "power", "v": 0}` | edge'in komut sayacı (≥ 2^63) |
| Başarılı ACK (cihaz → edge) | `{"id": 17, "ok": true}` | cihazın kendi sayacı (telemetriyle ortak) |
| Başarısız ACK | `{"id": 17, "ok": false, "err": "geçersiz değer"}` | cihazın kendi sayacı |

Cihaz simülatörü bir komut geldiğinde:
1. `envelope.open()` hata verirse ya da bölüm 3'teki kurallardan geçmezse: **yok sayar**, ekrana yazar, ACK göndermez.
2. `c` bu cihazın komutu değilse ya da `v` aralık dışındaysa: `ok: false` ACK.
3. Uygular (ör. ampulü kapatır), `ok: true` ACK gönderir, **hemen yeni durumu telemetri olarak** yollar.

Komut adları ve aralıkları: `DEVICES[id].commands` (bölüm 2 tablosu).

---

## 9. Edge adaptör arayüzü

Her protokol ayrı bir **adaptör**den girer. Adaptörün tek işi: taşıma katmanından (MQTT, HTTP, UDP) zarf
baytlarını almak ve edge çekirdeğine vermek. Adaptör **şifre çözmez, veritabanına dokunmaz.**

Edge çekirdeği (`edge/core.py`, Gökçe, #6) şu iki fonksiyonu sağlar:

```python
from common.models import IngestStatus   # "ok" | "bad_format" | "unknown_device" | "bad_tag" | "replay"

async def ingest(packet: bytes, protocol: str, kind: str = "telemetry") -> IngestStatus:
    """protocol: "mqtt" | "http" | "ble";  kind: "telemetry" | "ack".
    Zarfı doğrular (bölüm 3), kabul ederse işler ve kaydeder; reddederse security_events'e yazar."""

async def next_command(device_id: str) -> bytes | None:
    """Cihaz için bekleyen ilk komutun şifreli zarfı; yoksa None. Döndürülen komut 'sent' olur."""
```

HTTP adaptörü (`edge/adapters/http_adapter.py`, Aleyna, #11) bir FastAPI `APIRouter` olarak yazılır;
edge'in `edge/main.py` dosyası onu `app.include_router(http_adapter.router)` ile ekler:

```python
from fastapi import APIRouter, Request, Response
from edge import core

router = APIRouter()
CODES = {"ok": 204, "bad_format": 400, "bad_tag": 401, "unknown_device": 404, "replay": 409}

@router.post("/ingest/http")
async def ingest_http(request: Request) -> Response:
    body = await request.body()
    ...   # 1024 bayt sınırı, core.ingest(body, "http", "telemetry"), CODES ile yanıt
```

**`edge/core.py` hazır olmadan test etmek için** sahte çekirdek kullanın (pytest `monkeypatch`):

```python
async def sahte_ingest(packet, protocol, kind="telemetry"):
    return "ok" if len(packet) >= 37 else "bad_format"
monkeypatch.setattr("edge.core.ingest", sahte_ingest)
```

---

## 10. İşleme modülü `Processor` (#7)

Dosya: `edge/processing/processor.py`. **Saf Python:** veritabanı, ağ, `time.time()` yok; zamanı parametre
olarak alır. Böylece pytest ile tek başına test edilir. Edge her doğrulanmış telemetride `process()`,
her 10 sn'de `flush()` çağırır ve sonucu kaydeder.

```python
from common.models import Aggregate, Alert, ProcessOutput, Reading

class Processor:
    def __init__(self) -> None: ...

    def process(self, device_id: str, counter: int, ts: int, payload: dict) -> ProcessOutput:
        """Bir telemetri paketini işler (payload ör. {"t": 23.4, "h": 41})."""

    def flush(self, now: int) -> list[Aggregate]:
        """now'ın dakikasından önceki, henüz kapanmamış tüm dakika özetlerini kapatıp döndürür."""
```

`ProcessOutput` = `readings: list[Reading]`, `aggregates: list[Aggregate]`, `alerts: list[Alert]`
(modeller bölüm 11'de, `common/models.py`'de hazır).

**Adımlar** (payload'daki her anahtar için, sırayla):

1. **Şema:** anahtar `DEVICES[device_id].keys` içinde değilse ya da değer sayı değilse (`bool` → 0/1 sayılır)
   **atla**. Metrik bilgisi `METRICS[anahtar]`. Bilinmeyen `device_id` → `ValueError`.
2. **Aralık:** değer `min..max` dışındaysa `flag="out_of_range"` ile **mutlaka** bir `Reading` üret, sonraki
   adımlara **sokma**.
3. **Anomali (z-skoru)**, yalnızca `zscore=True` metriklerde: aynı (cihaz, metrik) için son **60** geçerli değer
   (şimdiki hariç) en az **10** taneyse ve standart sapma (`statistics.pstdev`) > 0 ise
   `z = |x - ortalama| / sapma`. `z > 3` ise `flag="anomaly"` ve `rule="anomaly"`, `level="warning"` alarmı.
   Değer sonra pencereye eklenir.
4. **Deadband (filtre):** aynı (cihaz, metrik) için **son üretilen** değerden farkı `< deadband` ise `Reading`
   üretme (deadband 0 ise: aynı değerse üretme). İlk değer ve `anomaly` işaretli değer her zaman üretilir.
5. **Dakika özeti:** geçerli her değer (anomali dahil, aralık dışı hariç; deadband'den **önce**) dakikasına
   (`ts // 60 * 60`) eklenir. Aynı (cihaz, metrik) için daha sonraki bir dakikadan değer gelince önceki dakika
   kapanır ve o çağrının `aggregates` listesinde döner. `avg` 2 basamağa yuvarlanır.
6. **Kurallar** (geçerli değerlerle):

| `rule` | Koşul | `level` |
|---|---|---|
| `temp_high` | `temperature > 30` | `critical` |
| `hr_high` | `heart_rate > 120` | `warning` |
| `night_intrusion` | Türkiye saatiyle 22:00–06:00 arası **ve** en son `motion == 1` **ve** en son `door == 1` (hangi cihazdan gelirse) | `critical` |

   Kurallar **kenar tetiklemeli**dir: koşul yanlıştan doğruya geçince **bir** alarm; koşul doğru kaldıkça yeni
   alarm yok; yanlış olunca yeniden kurulur. `temp_high`/`hr_high` cihaz başına, `night_intrusion` ev geneli.

**Kimlikler ve alanlar:**
- `Reading.id = f"{device_id}:{counter}:{metric_adi}"` (ör. `th01:1733312345000:temperature`). Aynı paket tekrar
  işlense de aynı id çıkar; bulut çift kayıt yapmaz.
- `Reading.hash` boş bırakılır (`""`); edge kaydederken doldurur.
- `Alert.id = uuid.uuid4().hex`, `Alert.ts` = tetikleyen ölçümün `ts`'i, `message` Türkçe kısa açıklama
  (ör. `"Salon sıcaklığı 31.2 °C (> 30)"`).

**Örnek test fikirleri:** aynı değer iki kez → ikincisi yok; 29 → 31 → 31 → 29 → 31 sıcaklık → 2 alarm;
`{"t": 200}` → `out_of_range`; 30 tane ~22 sonra 40 → `anomaly`; 00:30'da hareket=1 ve kapı=1 → `night_intrusion`
(not: 00:30 Türkiye = 21:30 UTC önceki gün).

---

## 11. Veri şeması

Kodda: `common/models.py` (Pydantic). Edge SQLite ve bulut Postgres tabloları aynı alanları kullanır.
API'nin JSON'u da bu alan adlarıyla gelir.

| Model / tablo | Alanlar |
|---|---|
| `Device` / `devices` | `id`, `name`, `room`, `protocol` (`mqtt`/`http`/`ble`), `status` (`online`/`offline`/`unknown`), `last_seen` (ts ya da `null`), `commands` (komut adları) |
| `Reading` / `readings` | `id` (str), `device_id`, `ts`, `metric`, `value` (float), `flag` (`null`/`out_of_range`/`anomaly`), `hash` (Ascon-Hash256 hex) |
| `Aggregate` / `aggregates` | `device_id`, `minute` (dakika başı ts), `metric`, `avg`, `min`, `max`, `count` |
| `Alert` / `alerts` | `id`, `device_id`, `ts`, `rule` (`temp_high`/`hr_high`/`night_intrusion`/`anomaly`/`offline`), `level` (`info`/`warning`/`critical`), `message`, `resolved` (bool) |
| `Command` / `commands` | `id` (int), `device_id`, `command`, `value` (int), `status` (`pending`/`sent`/`acked`/`failed`), `created_ts`, `updated_ts`, `detail` |
| `SecurityEvent` / `security_events` | `id`, `ts`, `device_id` (ya da `null`), `kind` (`replay`/`bad_tag`/`unknown_device`/`bad_format`), `protocol`, `detail` |
| `outbox` (yalnız edge) | `id`, `payload`, `attempts`, `sent` |

**Bütünlük özeti:** `reading_hash(r)` = Ascon-Hash256(`"<id>|<device_id>|<ts>|<metric>|<repr(value)>"`) hex.
Panel `GET /readings/{id}/verify` ile kontrol eder.

---

## 12. Bulut API ve mock API (#8, #9)

Gerçek API (#8) Render'da, mock API (#3) yerelde çalışır. **Uç noktalar, parametreler ve JSON aynıdır**; panel
yalnızca `API_BASE_URL` değiştirerek birinden ötekine geçer.

**Mock'u çalıştırma:** `uvicorn cloud.mock_api:app --reload --port 8000` → `http://localhost:8000/docs`
(Swagger'dan her uç nokta denenebilir). Mock sahte veri üretir: her saatin 50–52. dakikasında sıcaklık alarmı,
20. dakikasında nabız uyarısı, 40–44. dakikasında bileklik offline; komutlar 1 sn'de `sent`, 3 sn'de `acked` olur.

### Giriş (JWT)

`POST /auth/token` gövde `{"username": "...", "password": "..."}` → `{"access_token": "...", "token_type": "bearer", "expires_in": 900}`.
Sonraki her istekte başlık: `Authorization: Bearer <access_token>`. Token yok/bozuk/süresi dolmuş → `401`;
panel `401` alınca yeniden giriş yapar. Panel kullanıcısı `PANEL_USER`/`PANEL_PASSWORD`, edge kullanıcısı
`EDGE_ID`/`EDGE_SECRET` (token'da `role` = `panel` ya da `edge`).

### Panelin kullandığı uç noktalar (rol `panel`)

| Yöntem ve yol | Parametreler | Yanıt |
|---|---|---|
| `GET /health` | (token gerekmez) | `{"status": "ok"}` |
| `GET /devices` | — | `list[Device]` |
| `GET /readings` | `device_id`, `metric`, `since` (vars. şimdi−3600), `until`, `limit` (vars. 1000) | `list[Reading]`, **eskiden yeniye**; fazlaysa en yeni `limit` tanesi |
| `GET /readings/latest` | — | her (cihaz, metrik) için son `Reading` |
| `GET /readings/{id}/verify` | — | `{"id", "stored_hash", "computed_hash", "ok"}`; yoksa `404` |
| `GET /aggregates` | `device_id`, `metric`, `since` (vars. şimdi−3600) | `list[Aggregate]`, eskiden yeniye |
| `GET /alerts` | `resolved` (true/false), `device_id`, `limit` (vars. 100) | `list[Alert]`, **yeniden eskiye** |
| `POST /alerts/{id}/resolve` | — | güncel `Alert`; yoksa `404` |
| `GET /commands` | `device_id`, `limit` (vars. 50) | `list[Command]`, yeniden eskiye |
| `POST /commands` | gövde `{"device_id": "lb01", "command": "power", "value": 0}` | `201` + `Command` (`pending`); cihaz yoksa `404`, komut/değer geçersizse `422` |
| `GET /security-events` | `limit` (vars. 100) | `list[SecurityEvent]`, yeniden eskiye |

Panel örneği (httpx; Streamlit'te token'ı `st.session_state`'te tutun):

```python
import os, httpx
API = os.getenv("API_BASE_URL", "http://localhost:8000")
tok = httpx.post(f"{API}/auth/token", json={"username": "admin", "password": "admin"}).json()["access_token"]
h = {"Authorization": f"Bearer {tok}"}
olcumler = httpx.get(f"{API}/readings", params={"device_id": "th01", "metric": "temperature"},
                     headers=h, timeout=60).json()          # Render uykudan kalkarken ~1 dk sürebilir
httpx.post(f"{API}/commands", json={"device_id": "lb01", "command": "power", "value": 0}, headers=h)
```

### Edge'in kullandığı uç noktalar (rol `edge`, yalnızca gerçek API'de)

| Yöntem ve yol | Gövde | Yanıt |
|---|---|---|
| `POST /ingest/batch` | `IngestBatch` (`edge_id`, `readings`, `aggregates`, `alerts`, `security_events`, `devices`) | `{"accepted": n, "duplicates": m}`; aynı id ikinci kez gelirse yok sayılır |
| `GET /commands/pending` | — | `list[Command]` (`pending` olanlar) |
| `POST /commands/{id}/status` | `{"status": "sent"/"acked"/"failed", "detail": null}` | güncel `Command` |

---

## 13. Saldırı scripti için beklenen sonuçlar (#12)

Senaryo: saldırgan broker'a erişti (ACL'deki `attacker` kullanıcısı), paketleri okuyup yeniden gönderebiliyor
ama cihaz anahtarını bilmiyor.

| Saldırı | Nasıl | Edge sonucu (`security_events.kind`) |
|---|---|---|
| Replay | `telemetry` topic'inden bir paket yakala, aynısını tekrar yayınla | `replay` |
| Eski paket | 60 sn'den eski bir paketi gönder | `replay` |
| Tamper (şifreli kısım) | paketin ortasından bir baytı değiştir (`b[30] ^= 1`) | `bad_tag` |
| Tamper (başlık) | sayacı büyüt (bayt 5–12) ki replay'e takılmasın | `bad_tag` (başlık AD olduğu için tag tutmaz) |
| Sahte cihaz | `cihaz_id`'si `zz99` olan paket | `unknown_device` |
| Bozuk paket | 10 baytlık rastgele veri | `bad_format` |

Hiçbiri `readings`'e girmemeli; hepsi panelde "Güvenlik olayları" altında görünmeli.
