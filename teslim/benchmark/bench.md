# Benchmark sonuçları (2026-12-17 12:15)

Ortam: Intel(R) Xeon(R) Processor @ 2.30GHz, Python 3.13.18, Linux

## Tablo 1. AEAD karşılaştırması (işlem başı medyan süre)

| Algoritma | Veri (B) | Şifreleme (µs) | Çözme (µs) | Nonce (B) | Tag (B) |
|---|---:|---:|---:|---:|---:|
| Ascon-AEAD128 (saf Python) | 16 | 144.8 | 145.9 | 16 | 16 |
| AES-128-GCM (OpenSSL) | 16 | 0.7 | 0.7 | 12 | 16 |
| ChaCha20-Poly1305 (OpenSSL) | 16 | 1.8 | 1.9 | 12 | 16 |
| Ascon-AEAD128 (saf Python) | 32 | 181.8 | 249.3 | 16 | 16 |
| AES-128-GCM (OpenSSL) | 32 | 0.5 | 0.5 | 12 | 16 |
| ChaCha20-Poly1305 (OpenSSL) | 32 | 1.3 | 1.3 | 12 | 16 |
| Ascon-AEAD128 (saf Python) | 64 | 200.8 | 210.0 | 16 | 16 |
| AES-128-GCM (OpenSSL) | 64 | 0.6 | 0.7 | 12 | 16 |
| ChaCha20-Poly1305 (OpenSSL) | 64 | 1.6 | 1.3 | 12 | 16 |
| Ascon-AEAD128 (saf Python) | 256 | 733.6 | 548.7 | 16 | 16 |
| AES-128-GCM (OpenSSL) | 256 | 0.8 | 0.8 | 12 | 16 |
| ChaCha20-Poly1305 (OpenSSL) | 256 | 2.1 | 2.2 | 12 | 16 |
| Ascon-AEAD128 (saf Python) | 1024 | 2211.0 | 2040.8 | 16 | 16 |
| AES-128-GCM (OpenSSL) | 1024 | 0.9 | 0.9 | 12 | 16 |
| ChaCha20-Poly1305 (OpenSSL) | 1024 | 2.2 | 2.1 | 12 | 16 |

## Tablo 2. Paket boyutu ve ek yük (zarf = 17 B AD + 4 B nonce parçası + veri + 16 B tag)

| Cihaz | Protokol | Düz JSON (B) | Şifreli zarf (B) | Ek yük (B) | Ek yük / zarf |
|---|---|---:|---:|---:|---:|
| th01 | mqtt | 17 | 54 | 37 | %69 |
| mo01 | mqtt | 7 | 44 | 37 | %84 |
| lb01 | mqtt | 15 | 52 | 37 | %71 |
| pl01 | http | 17 | 54 | 37 | %69 |
| dr01 | ble | 16 | 53 | 37 | %70 |
| hr01 | ble | 10 | 47 | 37 | %79 |

## Tablo 3. Edge tarafı işlem süreleri

| Adım | Medyan | Verim |
|---|---:|---:|
| envelope.seal() (th01, Ascon şifreleme + JSON) | 226 µs | 4422 paket/sn |
| envelope.open() (doğrula + çöz + JSON) | 187 µs | 5360 paket/sn |
| Processor.process() (deadband, özet, kural, z-skoru) | 107.6 µs | 9290 mesaj/sn |
| core.ingest() kabul (open + replay + process + SQLite) | 1035 µs (p95 1737) | 926 mesaj/sn |
| core.ingest() red (replay) | 377 µs | |

## Tablo 4. Yerel işlemenin buluta giden veriye etkisi (1 saatlik simülasyon, 6 cihaz)

| | Ham (işlemesiz) | process() sonrası | Azalma |
|---|---:|---:|---:|
| Ölçüm satırı | 4431 | 1405 (+600 dakika özeti) | %68 |
| /ingest/batch JSON | 791 KiB | 314 KiB | %60 |

| Cihaz | Ham ölçüm | Kalan | Azalma |
|---|---:|---:|---:|
| th01 | 1440 | 265 | %82 |
| mo01 | 91 | 32 | %65 |
| lb01 | 130 | 8 | %94 |
| pl01 | 720 | 68 | %91 |
| dr01 | 250 | 7 | %97 |
| hr01 | 1800 | 1025 | %43 |
