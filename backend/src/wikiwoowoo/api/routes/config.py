"""Public runtime config for the SPA (no secrets)."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel

from wikiwoowoo.api.deps import StateDep

router = APIRouter(prefix="/v1", tags=["config"])


class PublicConfig(BaseModel):
    registration_mode: str
    email_verification: bool


@router.get("/config", response_model=PublicConfig)
async def public_config(state: StateDep) -> PublicConfig:
    """What the sign-up page needs to know."""
    cfg = state.settings
    return PublicConfig(
        registration_mode=cfg.REGISTRATION_MODE,
        email_verification=cfg.EMAIL_VERIFICATION_ENABLED,
    )
