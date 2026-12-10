"""Genel bakış: cihaz durumları, son değerler, açık alarm ve güvenlik olayı sayıları."""
import time

import pandas as pd
import streamlit as st

from panel import api, ui

st.title("🏠 Genel bakış")


@st.fragment(run_every=10)
def overview() -> None:
    devices = api.get("/devices")
    latest = api.get("/readings/latest")
    open_alerts = api.get("/alerts", resolved="false")
    events = api.get("/security-events")
    hour_ago = int(time.time()) - 3600

    c1, c2, c3, c4 = st.columns(4)
    online = sum(d["status"] == "online" for d in devices)
    c1.metric("Çevrimiçi cihaz", f"{online} / {len(devices)}")
    c2.metric("Açık alarm", len(open_alerts))
    c3.metric("Kritik alarm", sum(a["level"] == "critical" for a in open_alerts))
    c4.metric("Güvenlik olayı (son 1 sa)", sum(e["ts"] >= hour_ago for e in events))

    values: dict[str, list[str]] = {}
    for r in sorted(latest, key=lambda r: r["metric"]):
        values.setdefault(r["device_id"], []).append(
            f"{ui.METRIC_TR.get(r['metric'], r['metric'])}: {ui.format_value(r['metric'], r['value'])}")
    rows = [{"Cihaz": d["id"], "Ad": d["name"], "Oda": d["room"], "Protokol": d["protocol"].upper(),
             "Durum": ui.STATUS_ICON[d["status"]], "Son görülme": ui.ts_str(d["last_seen"]),
             "Son değerler": " · ".join(values.get(d["id"], [])) or "—"} for d in devices]
    st.subheader("Cihazlar")
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")

    if open_alerts:
        st.subheader("Son açık alarmlar")
        for a in open_alerts[:5]:
            st.write(f"{ui.LEVEL_ICON[a['level']]} · {ui.ts_str(a['ts'])} · "
                     f"**{a['device_id']}** · {a['message']}")
    st.caption(f"Her 10 sn'de yenilenir · son: {ui.ts_str(int(time.time()))} (TR)")


overview()
