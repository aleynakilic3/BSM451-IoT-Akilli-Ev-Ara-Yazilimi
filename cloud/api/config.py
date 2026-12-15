"""Bulut API ayarları (#8). Hepsi ortam değişkeninden (.env ya da Render > Environment) okunur.

| Değişken          | Ne işe yarar                                              |
|-------------------|-----------------------------------------------------------|
| DATABASE_URL      | Supabase Postgres (session pooler, 5432). Boşsa yerel SQLite: cloud.db |
| JWT_SECRET        | Token imzalama anahtarı (uzun rastgele metin)             |
| JWT_TTL_MIN       | Token ömrü, dakika (vars. 15)                             |
| PANEL_USER        | Panel kullanıcı adı (vars. admin)                         |
| PANEL_PASSWORD    | Panel parolası                                            |
| EDGE_ID           | Edge'in kullanıcı adı (vars. edge-01)                     |
| EDGE_SECRET       | Edge'in parolası (edge'in .env'sindekiyle aynı)           |
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()

# Edge "online" dese bile bu kadar saniyedir veri gelmeyen cihaz panelde "offline" görünür
# (edge kapanırsa ya da internet koparsa cihazlar sonsuza kadar "online" kalmasın).
DEVICE_TIMEOUT_SEC = 120


@dataclass(frozen=True)
class Settings:
    database_url: str
    jwt_secret: str
    jwt_ttl_min: int
    panel_user: str
    panel_password: str
    edge_id: str
    edge_secret: str

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            database_url=os.getenv("DATABASE_URL") or "sqlite:///cloud.db",
            jwt_secret=os.getenv("JWT_SECRET", ""),
            jwt_ttl_min=int(os.getenv("JWT_TTL_MIN") or 15),
            panel_user=os.getenv("PANEL_USER") or "admin",
            panel_password=os.getenv("PANEL_PASSWORD", ""),
            edge_id=os.getenv("EDGE_ID") or "edge-01",
            edge_secret=os.getenv("EDGE_SECRET", ""),
        )

    def check(self) -> None:
        """Gizli bilgiler boşsa API hiç açılmasın (boş parolayla giriş olmasın)."""
        missing = [name for name, value in [("JWT_SECRET", self.jwt_secret),
                                             ("PANEL_PASSWORD", self.panel_password),
                                             ("EDGE_SECRET", self.edge_secret)] if not value]
        if missing:
            raise RuntimeError(f"ortam değişkeni eksik: {', '.join(missing)} (.env ya da Render > Environment)")
        if len(self.jwt_secret) < 32:
            raise RuntimeError("JWT_SECRET en az 32 karakter olmalı")
