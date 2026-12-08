# UML sıralama diyagramları (#16)

| Dosya | İçerik |
|---|---|
| 01-telemetri-akisi | Sensör → Mosquitto → edge (doğrulama, Processor, SQLite) → HTTPS + JWT ile bulut API |
| 02-replay-reddi | Replay ve eski paket saldırısı → `replay` |
| 03-tamper-reddi | Şifreli kısım ve başlık değişikliği → `bad_tag`; ayrıca `unknown_device`, `bad_format` |

Kaynaklar `.mmd` (Mermaid). Düzenlemek için içeriği https://mermaid.live adresine yapıştırın, oradan PNG/SVG indirin.
Diyagramlar CONTRACTS.md bölüm 3, 5, 9, 10, 12 ve 13'e göre çizildi; `edge/core.py` ve `edge/uplink` yazılınca adımlar kodla karşılaştırılmalı.
