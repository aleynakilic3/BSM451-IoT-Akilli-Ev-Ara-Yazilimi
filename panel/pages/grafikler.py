"""Ölçümler: seçilen cihaz/metrik için ham ölçüm ve dakikalık özet grafiği, bütünlük doğrulama."""
import time

import pandas as pd
import streamlit as st

from common.devices import DEVICES
from panel import api, ui

st.title("📈 Ölçümler")

c1, c2, c3 = st.columns(3)
dev = c1.selectbox("Cihaz", list(DEVICES), format_func=ui.device_label)
metric = c2.selectbox("Metrik", ui.device_metrics(dev), format_func=ui.metric_label)
hours = c3.select_slider("Zaman aralığı", options=[0.25, 0.5, 1, 2, 3], value=1,
                         format_func=lambda h: f"{int(h * 60)} dk" if h < 1 else f"{h:g} sa")


@st.fragment(run_every=10)
def charts() -> None:
    since = int(time.time() - hours * 3600)
    readings = api.get("/readings", device_id=dev, metric=metric, since=since, limit=5000)
    aggs = api.get("/aggregates", device_id=dev, metric=metric, since=since)
    if not readings:
        st.info("Bu aralıkta ölçüm yok.")
        return

    df = pd.DataFrame(readings)
    df["zaman"] = ui.to_dt(df["ts"])
    last = df.iloc[-1]
    m1, m2, m3 = st.columns(3)
    m1.metric("Son değer", ui.format_value(metric, last["value"]), help=f"{ui.ts_str(int(last['ts']))}")
    m2.metric("Ölçüm sayısı", len(df))
    m3.metric("İşaretli ölçüm", int(df["flag"].notna().sum()) if "flag" in df else 0,
              help="out_of_range ya da anomaly")

    st.subheader(f"Ham ölçümler · {ui.metric_label(metric)}")
    # Not: ölçümler yalnızca değişince kaydedilir (deadband), aradaki noktalar çizgiyle birleşir
    st.altair_chart(ui.time_chart(df, ["value"], 280), width="stretch")

    if aggs:
        st.subheader("Dakikalık özet (ort / min / maks)")
        ag = pd.DataFrame(aggs)
        ag["zaman"] = ui.to_dt(ag["minute"])
        st.altair_chart(ui.time_chart(ag, ["avg", "min", "max"], 220), width="stretch")

    with st.expander("Son 20 ölçüm"):
        t = df.tail(20).iloc[::-1]
        st.dataframe(pd.DataFrame({"Zaman (TR)": t["ts"].map(ui.ts_str), "Değer": t["value"],
                                   "İşaret": t["flag"].fillna("") if "flag" in t else "",
                                   "id": t["id"], "Özet (hash)": t["hash"].str[:16] + "…"}),
                     hide_index=True, width="stretch")
    st.session_state.verify_ids = df["id"].tail(50).iloc[::-1].tolist()


charts()

st.subheader("🔒 Bütünlük doğrulama")
st.caption("Seçilen ölçümün Ascon-Hash256 özeti bulutta yeniden hesaplanır ve kayıtlı özetle karşılaştırılır.")
ids = st.session_state.get("verify_ids", [])
if ids:
    rid = st.selectbox("Ölçüm", ids)
    if st.button("Doğrula"):
        try:
            v = api.get(f"/readings/{rid}/verify")
            (st.success if v["ok"] else st.error)(
                ("Özet tutuyor, kayıt değiştirilmemiş." if v["ok"] else "Özet TUTMUYOR, kayıt değiştirilmiş!")
                + f"\n\nKayıtlı:  `{v['stored_hash']}`\n\nHesaplanan: `{v['computed_hash']}`")
        except api.ApiError as e:
            st.error("Ölçüm bulunamadı (silinmiş olabilir)." if e.status == 404 else str(e))
