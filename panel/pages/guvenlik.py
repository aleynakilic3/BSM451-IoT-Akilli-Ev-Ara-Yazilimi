"""Güvenlik olayları: edge'in reddettiği paketler (replay, tamper, bilinmeyen cihaz, bozuk paket)."""
import pandas as pd
import streamlit as st

from panel import api, ui

st.title("🛡️ Güvenlik olayları")
st.caption("Bu paketler doğrulanamadığı için ölçümlere girmez; yalnızca burada görünür.")


@st.fragment(run_every=10)
def event_list() -> None:
    events = api.get("/security-events", limit=100)
    cols = st.columns(len(ui.KIND_TR))
    for col, (kind, label) in zip(cols, ui.KIND_TR.items()):
        col.metric(label, sum(e["kind"] == kind for e in events))
    if not events:
        st.success("Güvenlik olayı yok.")
        return
    st.dataframe(pd.DataFrame([{
        "Zaman (TR)": ui.ts_str(e["ts"]), "Tür": ui.KIND_TR.get(e["kind"], e["kind"]),
        "Cihaz": e["device_id"] or "(okunamadı)", "Protokol": e["protocol"].upper(),
        "Ayrıntı": e["detail"],
    } for e in events]), hide_index=True, width="stretch")


event_list()
