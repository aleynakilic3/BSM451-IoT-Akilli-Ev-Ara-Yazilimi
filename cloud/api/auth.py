"""JWT ile kimlik doğrulama ve yetkilendirme (#8).

Akış (CONTRACTS.md bölüm 12):
    1. İstemci `POST /auth/token` ile kullanıcı adı + parola gönderir.
    2. Doğruysa API imzalı bir JWT döndürür: {"sub": "admin", "role": "panel", "iat": ..., "exp": ...}
    3. İstemci sonraki her istekte `Authorization: Bearer <token>` başlığını yollar.
    4. API imzayı (HS256, JWT_SECRET) ve süreyi (exp) kontrol eder. Sunucu oturum tutmaz (stateless):
       kimin, hangi rolle geldiği token'ın içinde yazar.

Hatalar: token yok / bozuk / süresi dolmuş -> 401 Unauthorized, rol uymuyor -> 403 Forbidden.
İki rol var: `panel` (Streamlit paneli) ve `edge` (evdeki ara yazılım).
"""
from __future__ import annotations

import hmac
import time

import jwt
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from cloud.api.config import Settings

ALGORITHM = "HS256"
bearer = HTTPBearer(auto_error=False)


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def check_password(settings: Settings, username: str, password: str) -> str | None:
    """Kullanıcı adı/parola doğruysa rolü ("panel" ya da "edge") döndürür, değilse None.

    hmac.compare_digest: karşılaştırma süresi parolanın kaçıncı karakterde yanlış olduğunu
    belli etmez (zamanlama saldırısına karşı).
    """
    users = [(settings.panel_user, settings.panel_password, "panel"),
             (settings.edge_id, settings.edge_secret, "edge")]
    for user, secret, role in users:
        if (secret and hmac.compare_digest(username.encode(), user.encode())
                and hmac.compare_digest(password.encode(), secret.encode())):
            return role
    return None


def create_token(settings: Settings, username: str, role: str) -> tuple[str, int]:
    """(token, ömür_saniye)."""
    ttl = settings.jwt_ttl_min * 60
    now = int(time.time())
    claims = {"sub": username, "role": role, "iat": now, "exp": now + ttl}
    return jwt.encode(claims, settings.jwt_secret, algorithm=ALGORITHM), ttl


def current_user(cred: HTTPAuthorizationCredentials | None = Depends(bearer),
                 settings: Settings = Depends(get_settings)) -> dict:
    """Authorization başlığındaki token'ı doğrular, içindeki bilgileri (claims) döndürür."""
    if cred is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "token yok",
                            headers={"WWW-Authenticate": "Bearer"})
    try:
        return jwt.decode(cred.credentials, settings.jwt_secret, algorithms=[ALGORITHM],
                          options={"require": ["exp", "sub", "role"]})
    except jwt.ExpiredSignatureError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "token süresi doldu",
                            headers={"WWW-Authenticate": "Bearer"}) from None
    except jwt.PyJWTError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "geçersiz token",
                            headers={"WWW-Authenticate": "Bearer"}) from None


def require_role(role: str):
    """Uç noktayı yalnızca bu roldeki token'a açar: Depends(require_role("panel"))."""
    def checker(claims: dict = Depends(current_user)) -> dict:
        if claims.get("role") != role:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"bu işlem için '{role}' rolü gerekir")
        return claims
    return checker


panel_only = require_role("panel")
edge_only = require_role("edge")
