"""Giriş uç noktası: POST /auth/token (#8)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from cloud.api.auth import check_password, create_token, get_settings
from cloud.api.config import Settings
from common.models import LoginRequest, TokenResponse

router = APIRouter(tags=["giriş"])


@router.post("/auth/token", response_model=TokenResponse)
def login(body: LoginRequest, settings: Settings = Depends(get_settings)):
    """Kullanıcı adı + parola -> JWT. Panel: PANEL_USER/PANEL_PASSWORD, edge: EDGE_ID/EDGE_SECRET."""
    role = check_password(settings, body.username, body.password)
    if role is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "kullanıcı adı ya da parola yanlış")
    token, ttl = create_token(settings, body.username, role)
    return TokenResponse(access_token=token, expires_in=ttl)
