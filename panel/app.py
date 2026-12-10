"""IoT Akıllı Ev paneli (#9). Çalıştırma (repo kökünden, önce mock ya da gerçek API açık olmalı):

    uvicorn cloud.mock_api:app --port 8000
    streamlit run panel/app.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:            # "from common..." ve "from panel..." için
    sys.path.insert(0, str(ROOT))

import os

import streamlit as st

from panel import api

st.set_page_config(page_title="IoT Akıllı Ev", page_icon="🏠", layout="wide")


def login_page() -> None:
    st.title("🏠 IoT Akıllı Ev Paneli")
    h = api.health()
    if h is None:
        st.error(f"API'ye ulaşılamadı: {api.API}. Mock için: `uvicorn cloud.mock_api:app --port 8000`")
    elif h.get("mock"):
        st.info(f"Mock API'ye bağlı ({api.API}). Veriler sahtedir.")
    with st.form("login"):
        user = st.text_input("Kullanıcı adı", value=os.getenv("PANEL_USER", ""))
        pw = st.text_input("Parola", type="password")
        if st.form_submit_button("Giriş yap", type="primary"):
            try:
                api.login(user, pw)
                st.rerun()
            except api.ApiError as e:
                st.error("Kullanıcı adı ya da parola yanlış." if e.status == 401 else str(e))
            except Exception as e:      # bağlantı hatası vb.
                st.error(f"Bağlantı hatası: {e}")


if not api.logged_in():
    st.navigation([st.Page(login_page, title="Giriş", icon="🔑")], position="hidden").run()
else:
    with st.sidebar:
        st.caption(f"API: {api.API}")
        st.caption(f"Kullanıcı: {st.session_state.user}")
        if st.button("Çıkış yap"):
            api.logout()
            st.rerun()
    st.navigation([
        st.Page("pages/genel_bakis.py", title="Genel bakış", icon="🏠", default=True),
        st.Page("pages/grafikler.py", title="Ölçümler", icon="📈"),
        st.Page("pages/alarmlar.py", title="Alarmlar", icon="🚨"),
        st.Page("pages/komutlar.py", title="Komutlar", icon="🎛️"),
        st.Page("pages/guvenlik.py", title="Güvenlik olayları", icon="🛡️"),
    ]).run()
