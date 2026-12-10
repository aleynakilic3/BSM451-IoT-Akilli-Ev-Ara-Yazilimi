"""Bulut API istemcisi (#9). Mock API ile gerçek API aynı uç noktaları sunar (CONTRACTS.md bölüm 12);
geçiş için yalnızca .env'deki API_BASE_URL değişir.

Token st.session_state'te tutulur. 401 gelirse kayıtlı bilgilerle bir kez yeniden giriş yapılır,
yine 401 ise oturum kapatılır ve giriş ekranına dönülür.
"""
from __future__ import annotations

import os

import httpx
import streamlit as st
from dotenv import load_dotenv

load_dotenv()
API = os.getenv("API_BASE_URL", "http://localhost:8000").rstrip("/")
TIMEOUT = 60        # Render uykudan kalkarken ilk istek ~1 dk sürebilir


class ApiError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(f"{status}: {detail}")
        self.status, self.detail = status, detail


def _detail(r: httpx.Response) -> str:
    try:
        return str(r.json().get("detail", r.text))
    except ValueError:
        return r.text


def login(username: str, password: str) -> None:
    r = httpx.post(f"{API}/auth/token", json={"username": username, "password": password},
                   timeout=TIMEOUT)
    if r.status_code != 200:
        raise ApiError(r.status_code, _detail(r))
    st.session_state.token = r.json()["access_token"]
    st.session_state.user = username
    st.session_state._pw = password


def logout() -> None:
    for k in ("token", "user", "_pw"):
        st.session_state.pop(k, None)


def logged_in() -> bool:
    return "token" in st.session_state


def health() -> dict | None:
    try:
        return httpx.get(f"{API}/health", timeout=10).json()
    except (httpx.HTTPError, ValueError):
        return None


def _request(method: str, path: str, *, params: dict | None = None, json: dict | None = None):
    params = {k: v for k, v in (params or {}).items() if v is not None}
    for attempt in (1, 2):
        headers = {"Authorization": f"Bearer {st.session_state.get('token', '')}"}
        r = httpx.request(method, f"{API}{path}", params=params, json=json, headers=headers,
                          timeout=TIMEOUT)
        if r.status_code == 401 and attempt == 1 and "_pw" in st.session_state:
            try:
                login(st.session_state.user, st.session_state._pw)
                continue
            except ApiError:
                pass
        if r.status_code == 401:
            logout()
            st.rerun()
        if r.status_code >= 400:
            raise ApiError(r.status_code, _detail(r))
        return r.json()


def get(path: str, **params):
    return _request("GET", path, params=params)


def post(path: str, body: dict | None = None):
    return _request("POST", path, json=body)
