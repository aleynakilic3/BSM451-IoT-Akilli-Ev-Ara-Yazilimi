"""Bulut API (#8): FastAPI + JWT + Supabase PostgreSQL. Render'da çalışır.

    Ev (edge) --HTTPS + JWT--> bu API --SQL--> Supabase      Panel --HTTPS + JWT--> bu API

Çalıştırma (repo kökünden):
    uvicorn cloud.api.main:app --reload --port 8000        # yerel, DATABASE_URL boşsa cloud.db (SQLite)
    Tarayıcı: http://localhost:8000/docs                   # Swagger: tüm uç noktalar denenebilir
Render'da başlatma komutu:
    uvicorn cloud.api.main:app --host 0.0.0.0 --port $PORT

Uç noktalar mock API ile aynıdır (CONTRACTS.md bölüm 12). Dosyalar:
    config.py        ortam değişkenleri
    auth.py          JWT üretme/doğrulama, roller (panel, edge)
    db/tables.py     tablolar          db/database.py   bağlantı
    routes/auth.py   POST /auth/token
    routes/panel.py  panelin okuduğu/yazdığı uç noktalar
    routes/edge.py   edge'in veri gönderdiği, komut çektiği uç noktalar
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from cloud.api.config import Settings
from cloud.api.db.database import create_tables, make_engine
from cloud.api.routes import auth as auth_routes
from cloud.api.routes import edge as edge_routes
from cloud.api.routes import panel as panel_routes

logger = logging.getLogger("iot.cloud")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings.check()                       # eksik gizli bilgi varsa hiç açılma
        engine = make_engine(settings.database_url)
        create_tables(engine)                  # ilk açılışta tabloları oluşturur
        app.state.engine = engine
        logger.info("bulut API hazır, veritabanı: %s", engine.url.render_as_string(hide_password=True))
        yield
        engine.dispose()

    app = FastAPI(title="IoT Akıllı Ev · Bulut API", version="1.0", lifespan=lifespan)
    app.state.settings = settings

    @app.get("/health", tags=["genel"])
    def health():
        """Token gerektirmez. Render bununla servisin ayakta olduğunu kontrol eder."""
        return {"status": "ok"}

    app.include_router(auth_routes.router)
    app.include_router(edge_routes.router)     # /commands/pending, /commands/{id}/status ...
    app.include_router(panel_routes.router)    # /devices, /readings, /alerts, /commands ...
    return app


app = create_app()
