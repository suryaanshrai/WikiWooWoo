"""Cloudflare Turnstile server-side verification with kill switch (D-76)."""

from __future__ import annotations

import httpx
import structlog

from wikiwoowoo.core.errors import BadRequestError

TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"

logger = structlog.get_logger(__name__)


class TurnstileVerifier:
    """Verifies Turnstile tokens against Cloudflare siteverify API."""

    def __init__(
        self,
        *,
        secret_key: str | None,
        env_enabled: bool,
        http_client: httpx.AsyncClient | None = None,
        verify_url: str = TURNSTILE_VERIFY_URL,
    ) -> None:
        self._secret_key = secret_key
        self._env_enabled = env_enabled
        self._client = http_client
        self._verify_url = verify_url

    def is_enabled(self, *, db_flag_enabled: bool = True) -> bool:
        """Turnstile is enforced iff both env CAPTCHA_ENABLED and DB flag are True."""
        return self._env_enabled and db_flag_enabled

    async def verify(
        self,
        token: str | None,
        *,
        remote_ip: str | None = None,
        db_flag_enabled: bool = True,
    ) -> None:
        """Verify ``token`` or raise BadRequestError(code='captcha_failed')."""
        if not self.is_enabled(db_flag_enabled=db_flag_enabled):
            return

        if not token or not token.strip():
            raise BadRequestError(
                "Verification challenge token is required.",
                code="captcha_failed",
            )

        if not self._secret_key:
            logger.error("turnstile_secret_missing")
            raise BadRequestError(
                "Verification challenge could not be completed.",
                code="captcha_failed",
            )

        payload: dict[str, str] = {
            "secret": self._secret_key,
            "response": token.strip(),
        }
        if remote_ip:
            payload["remoteip"] = remote_ip

        try:
            if self._client is not None:
                resp = await self._client.post(self._verify_url, data=payload, timeout=5.0)
            else:
                async with httpx.AsyncClient(timeout=5.0) as client:
                    resp = await client.post(self._verify_url, data=payload)
        except httpx.HTTPError as exc:
            logger.warning("turnstile_request_failed", error=type(exc).__name__)
            raise BadRequestError(
                "Verification challenge failed. Please try again.",
                code="captcha_failed",
            ) from exc

        if resp.status_code != 200:
            logger.warning("turnstile_http_error", status_code=resp.status_code)
            raise BadRequestError(
                "Verification challenge failed. Please try again.",
                code="captcha_failed",
            )

        try:
            data = resp.json()
        except ValueError as exc:
            logger.warning("turnstile_invalid_json")
            raise BadRequestError(
                "Verification challenge failed. Please try again.",
                code="captcha_failed",
            ) from exc

        if not isinstance(data, dict) or data.get("success") is not True:
            error_codes = data.get("error-codes", []) if isinstance(data, dict) else []
            logger.info("turnstile_rejected", error_codes=error_codes)
            raise BadRequestError(
                "Verification challenge failed. Please try again.",
                code="captcha_failed",
            )
