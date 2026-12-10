"""Komutlar: cihaza komut gönder, durumunu (pending → sent → acked/failed) izle."""
import pandas as pd
import streamlit as st

from common.devices import DEVICES
from panel import api, ui

st.title("🎛️ Komutlar")

controllable = [d for d in DEVICES.values() if d.commands]
c1, c2, c3 = st.columns(3)
dev = c1.selectbox("Cihaz", [d.id for d in controllable], format_func=ui.device_label)
spec = c2.selectbox("Komut", DEVICES[dev].commands, format_func=lambda c: c.name)
if (spec.min, spec.max) == (0, 1):
    value = int(c3.toggle("Açık / etkin", value=True))
else:
    value = c3.number_input(f"Değer ({spec.min}–{spec.max})", spec.min, spec.max,
                            value=min(max(50, spec.min), spec.max), step=1)

if st.button("Gönder", type="primary"):
    try:
        cmd = api.post("/commands", {"device_id": dev, "command": spec.name, "value": int(value)})
        st.toast(f"Komut #{cmd['id']} kuyruğa alındı: {dev} {spec.name}={value}")
    except api.ApiError as e:
        st.error(f"Komut reddedildi ({e.status}): {e.detail}")


@st.fragment(run_every=2)
def command_list() -> None:
    cmds = api.get("/commands", limit=50)
    if not cmds:
        st.info("Henüz komut yok.")
        return
    st.dataframe(pd.DataFrame([{
        "#": c["id"], "Cihaz": c["device_id"], "Komut": c["command"], "Değer": c["value"],
        "Durum": ui.CMD_ICON[c["status"]], "Oluşturma": ui.ts_str(c["created_ts"]),
        "Güncelleme": ui.ts_str(c["updated_ts"]), "Açıklama": c.get("detail") or "",
    } for c in cmds]), hide_index=True, width="stretch")
    st.caption("Her 2 sn'de yenilenir. ACK 30 sn içinde gelmezse komut 'başarısız' olur.")


st.subheader("Son komutlar")
command_list()
