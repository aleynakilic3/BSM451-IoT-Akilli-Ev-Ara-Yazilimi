# Yerel MQTT broker

Bu Mosquitto kurulumu yalnızca geliştirme içindir. Port sadece `127.0.0.1` üzerinde açılır ve anonim bağlantı kapalıdır. Topic biçimi `ev/<oda>/<cihaz-id>/<kanal>`; oda ve topic bilgisi `common.devices` kaydından gelir.

## Parola dosyası

Docker Desktop ve Docker Compose kurulu olmalıdır. Depo kökünde PowerShell ile çalıştırın:

```powershell
docker run --rm -it -v "${PWD}/broker:/work" eclipse-mosquitto:2 mosquitto_passwd -c /work/passwd edge
docker run --rm -it -v "${PWD}/broker:/work" eclipse-mosquitto:2 mosquitto_passwd /work/passwd th01
docker run --rm -it -v "${PWD}/broker:/work" eclipse-mosquitto:2 mosquitto_passwd /work/passwd mo01
docker run --rm -it -v "${PWD}/broker:/work" eclipse-mosquitto:2 mosquitto_passwd /work/passwd lb01
docker compose up -d mosquitto
```

Komutlar sırayla `edge` ve üç MQTT cihazı için parolaları etkileşimli ister. Sensör parolalarını `.env` içindeki `MQTT_PASS_TH01`, `MQTT_PASS_MO01`, `MQTT_PASS_LB01` alanlarına yazın. Parolaları koda eklemeyin; `broker/passwd` Git dışında tutulur. İlk komuttan sonrakilerde `-c` kullanmayın; aksi hâlde önceki kullanıcılar silinir.

## Erişim sınırları

- `th01`, `mo01`, `lb01` kendi telemetry, status ve ACK topic'lerine yazabilir, kendi komut topic'lerini okuyabilir.
- `edge`, cihazların telemetry, status ve ACK topic'lerini okuyabilir, komut topic'lerine yazabilir.
- `attacker` yalnızca kontrollü saldırı demosu için tüm `ev/#` topic'lerine erişebilir.
- Simülatör, cihaz anahtarlarını `common.devices.device_key()` üzerinden `.env` dosyasından alır. `.env` Git dışında tutulur.

Depo kökünde `python -m devices.mqtt_simulator --device th01 --count 5` ile bir şifreli sensör, `--device all` ile üç MQTT cihazını art arda çalıştırın. Yalnızca yerel ACL duman denemesi için tek cihazda `--plaintext` seçilebilir; bu seçenek şifrelenmemiş JSON yollar ve gerçek telemetride kullanılmamalıdır. `docker compose logs -f mosquitto` broker günlüklerini gösterir; `docker compose down` broker'ı durdurur. Bu yapılandırma yerel geliştirme içindir.
