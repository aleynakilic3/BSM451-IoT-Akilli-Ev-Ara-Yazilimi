# #14 Wireshark + benchmark

| Dosya | Ne yapar |
|---|---|
| `bench.py` | Ascon-AEAD128 / AES-128-GCM / ChaCha20-Poly1305 süreleri, zarf boyutu, `envelope.seal/open`, `Processor.process()`, `core.ingest()` süresi, yerel işlemenin buluta giden veriyi ne kadar azalttığı |
| `pcap_ozet.py` | tcpdump/Wireshark yakalamasını tshark ile özetler (paket türleri, şifreli/düz boyut, entropi, broker gecikmesi, HTTP gövdesi) |
| `grafik.py` | `results/bench.json`'dan üç PNG grafik (matplotlib gerekir) |
| `results/` | 17.12.2026 ölçümü: `bench.md`, `bench.json`, `pcap_ozet.md`, grafikler, `wireshark/` ekran görüntüleri |

## Çalıştırma

```bash
pip install -r requirements.txt matplotlib
python -m benchmarks.bench          # ~1 dk, results/bench.md + bench.json
python -m benchmarks.grafik         # results/grafik_*.png
```

Wireshark yakalaması (broker, edge ve simülatör çalışırken):

```bash
sudo tcpdump -i lo -w mqtt.pcap 'tcp port 1883'     # ya da Wireshark: loopback, süzgeç tcp.port == 1883
python -m devices.mqtt_simulator --device all --count 10 --interval 0.3 --seed 42
python -m devices.mqtt_simulator --device th01 --count 3 --plaintext   # karşılaştırma için şifresiz
python -m devices.attack --device th01                                  # saldırılar
sudo tcpdump -i lo -w http.pcap 'tcp port 8001'     # HTTP priz
python -m devices.http_plug --count 5 --interval 1
python -m benchmarks.pcap_ozet mqtt.pcap http.pcap
```

`.pcap` dosyaları `.gitignore`'da; yakalamada test broker'ının parolaları açık göründüğü için repoya konmaz.

## Sonuçların özeti (17.12.2026, Intel Xeon 2,3 GHz bulut VM, Python 3.13)

Paylaşımlı sanal makinede ölçüldü; tekrarlarda süreler %20-30 oynayabilir, büyüklük sıraları değişmez.

**Wireshark.** Şifreli telemetri PUBLISH'inin MQTT yükü 54 bayt (çerçeve 149 B). Yükte yalnızca
sürüm ve cihaz kimliği (`th01`) okunur; sıcaklık/nem değerleri görünmez. Aynı konuya `--plaintext`
ile gönderilen paket 20 bayt ve `{"t": 21.6, "h": 43}` doğrudan okunur (edge bunu `bad_format` ile
reddeder). Bayt entropisi şifreli yükte 5,49 bit/B (54 B'ta üst sınır 5,75), düz JSON'da 3,48.
`attack.py`'nin 6 saldırı paketi yakalamada görülüyor, 6'sı da edge'de reddedildi.
HTTP priz aynı 54 B zarfı `application/octet-stream` gövdesiyle yolluyor, edge 204 dönüyor.
1883 portu TLS'siz olduğu için CONNECT paketinde kullanıcı adı/parola açık görünüyor; veri
gizliliğini uçtan uca Ascon sağlıyor, gerçek kurulumda 8883 (MQTT over TLS) önerilir.

**Ek yük.** Her pakete sabit 37 B eklenir (17 B doğrulanan başlık + 4 B nonce parçası + 16 B tag).
Ölçümler kısa olduğu için bu, şifreli paketin %69-84'ü. AES-GCM ya da ChaCha20-Poly1305 ile aynı
tasarımda da tag 16 B olduğundan boyut aynı kalırdı; fark hızda ve donanım gereksinimindedir.

**Hız.** Repodaki saf Python Ascon 16 B'ı ~145 µs'de şifreliyor; OpenSSL'in C ile yazılmış (AES-NI
destekli) AES-GCM'i <1 µs, ChaCha20 ~2 µs. Bu fark algoritmadan değil uygulama dilinden geliyor.
Ascon'un üstünlüğü AES donanımı olmayan küçük mikrodenetleyicilerde (az kod, az RAM, yan kanal
direnci) ortaya çıkar; NIST bu yüzden onu hafif şifreleme standardı seçti (SP 800-232).
Yine de edge tarafında saf Python ile bile paket başı `open()` ~0,2 ms, tam kabul yolu
(çöz + replay + `process()` + SQLite) ~1 ms (saniyede ~900 paket); 6 cihazlık ev saniyede
1 paketin altında ürettiği için bu yeterlidir.

**Gecikme.** Yakalamada broker'ın cihaz PUBLISH'ini edge'e iletmesi medyan 112 µs, QoS 1
PUBLISH→PUBACK gidiş-dönüşü 136 µs. Cihazdan SQLite'a uçtan uca ~1,2 ms (yerel makine).

**Yerel işleme.** 1 saatlik simüle akışta (6 cihaz, CONTRACTS.md sıklıkları) `process()` deadband
filtresi buluta giden ölçüm satırını 4431'den 1405'e indiriyor (%68); dakika özetleri (600) eklenince
`/ingest/batch` JSON boyutu 791 KiB'dan 314 KiB'a düşüyor (%60). Yavaş değişen cihazlarda (kapı,
ampul, priz) azalma %90'ın üstünde, sürekli değişen nabızda %43.
