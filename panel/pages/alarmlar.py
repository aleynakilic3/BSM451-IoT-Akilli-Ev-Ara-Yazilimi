"""Alarmlar: listele, filtrele, çözüldü olarak işaretle."""
import pandas as pd
import streamlit as st

from common.devices import DEVICES
from panel import api, ui

st.title("🚨 Alarmlar")

c1, c2 = st.columns(2)
which = c1.radio("Göster", ["Açık", "Çözülmüş", "Tümü"], horizontal=True)
dev = c2.selectbox("Cihaz", [None, *DEVICES], format_func=lambda d: "Tümü" if d is None else ui.device_label(d))
resolved = {"Açık": "false", "Çözülmüş": "true", "Tümü": None}[which]


@st.fragment(run_every=10)
def alert_list() -> None:
    alerts = api.get("/alerts", resolved=resolved, device_id=dev, limit=100)
    if not alerts:
        st.success("Gösterilecek alarm yok.")
        return
    st.caption(f"{len(alerts)} alarm (yeniden eskiye)")
    for a in alerts:
        with st.container(border=True):
            c1, c2 = st.columns([5, 1])
            c1.markdown(f"{ui.LEVEL_ICON[a['level']]} · **{a['rule']}** · {ui.device_label(a['device_id'])}  \n"
                        f"{a['message']}  \n:gray[{ui.ts_str(a['ts'])} (TR)]")
            if a["resolved"]:
                c2.markdown("✔️ çözüldü")
            elif c2.button("Çözüldü", key=f"res-{a['id']}"):
                api.post(f"/alerts/{a['id']}/resolve")
                st.rerun()


alert_list()

with st.expander("Kurallar"):
    st.dataframe(pd.DataFrame([
        ("temp_high", "kritik", "Sıcaklık > 30 °C"),
        ("hr_high", "uyarı", "Nabız > 120 bpm"),
        ("night_intrusion", "kritik", "Gece hareket / kapı açılması"),
        ("anomaly", "uyarı", "z-skoru eşiği aşıldı"),
        ("offline", "bilgi", "Cihazdan 60 sn veri gelmedi"),
    ], columns=["Kural", "Seviye", "Koşul"]), hide_index=True)
