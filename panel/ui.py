"""Panel sayfalarının ortak yardımcıları: saat dilimi, cihaz/metrik adları, tablolar."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pandas as pd

from common.devices import DEVICES, METRICS

TR = timezone(timedelta(hours=3))     # CONTRACTS.md: zoneinfo değil sabit UTC+3
METRIC_BY_NAME = {m.name: m for m in METRICS.values()}

METRIC_TR = {"temperature": "Sıcaklık", "humidity": "Nem", "motion": "Hareket", "state": "Açık/kapalı",
             "brightness": "Parlaklık", "power": "Güç", "door": "Kapı", "battery": "Pil",
             "heart_rate": "Nabız"}
LEVEL_ICON = {"critical": "🔴 kritik", "warning": "🟠 uyarı", "info": "🔵 bilgi"}
STATUS_ICON = {"online": "🟢 çevrimiçi", "offline": "🔴 çevrimdışı", "unknown": "⚪ bilinmiyor"}
CMD_ICON = {"pending": "⏳ bekliyor", "sent": "📤 gönderildi", "acked": "✅ onaylandı",
            "failed": "❌ başarısız"}
KIND_TR = {"replay": "Tekrar (replay)", "bad_tag": "Bozuk etiket (tamper)",
           "unknown_device": "Bilinmeyen cihaz", "bad_format": "Bozuk paket"}


def ts_str(ts: int | None, fmt: str = "%d.%m %H:%M:%S") -> str:
    return "—" if ts is None else datetime.fromtimestamp(ts, TR).strftime(fmt)


def to_dt(series: pd.Series) -> pd.Series:
    """Unix saniye sütununu Türkiye saatine çevirir (grafik ekseni için tz bilgisi atılır)."""
    return pd.to_datetime(series, unit="s", utc=True).dt.tz_convert(TR).dt.tz_localize(None)


def device_label(dev_id: str | None) -> str:
    if dev_id is None:
        return "—"
    d = DEVICES.get(dev_id)
    return f"{dev_id} · {d.name} ({d.room})" if d else f"{dev_id} · kayıtsız"


def metric_label(name: str) -> str:
    m = METRIC_BY_NAME.get(name)
    unit = f" ({m.unit})" if m and m.unit else ""
    return f"{METRIC_TR.get(name, name)}{unit}"


def format_value(name: str, value: float) -> str:
    if name in ("motion", "door", "state"):
        return {"motion": ("yok", "VAR"), "door": ("kapalı", "AÇIK"),
                "state": ("kapalı", "açık")}[name][int(value)]
    m = METRIC_BY_NAME.get(name)
    v = f"{value:g}"
    return f"{v} {m.unit}" if m and m.unit else v


def device_metrics(dev_id: str) -> list[str]:
    return [METRICS[k].name for k in DEVICES[dev_id].keys]
