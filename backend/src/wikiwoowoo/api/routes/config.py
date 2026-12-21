"""Public runtime config for the SPA (no secrets)."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from wikiwoowoo.api.deps import StateDep

router = APIRouter(prefix="/v1", tags=["config"])


class PublicConfig(BaseModel):
    turnstile_site_key: str
    registration_mode: str
    email_verification: bool


@router.get("/config", response_model=PublicConfig)
async def public_config(state: StateDep) -> PublicConfig:
    """Turnstile site key (empty = captcha off), registration mode, verification flag."""
    cfg = state.settings
    key = cfg.TURNSTILE_SITE_KEY if cfg.CAPTCHA_ENABLED else ""
    return PublicConfig(
        turnstile_site_key=key,
        registration_mode=cfg.REGISTRATION_MODE,
        email_verification=cfg.EMAIL_VERIFICATION_ENABLED,
    )
