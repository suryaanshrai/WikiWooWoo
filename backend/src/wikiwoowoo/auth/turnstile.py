"""Checks captcha answers with Cloudflare Turnstile."""

from __future__ import annotations

import httpx
import structlog

from wikiwoowoo.core.errors import BadRequestError

TURNSTILE_VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"

logger = structlog.get_logger(__name__)


def _captcha_failed(
    message: str = "Verification challenge failed. Please try again.",
) -> BadRequestError:
    return BadRequestError(message, code="captcha_failed")


class TurnstileVerifier:
    def __init__(
        self, *, secret_key: str, env_enabled: bool, http_client: httpx.AsyncClient
    ) -> None:
        self._secret_key = secret_key
        self._env_enabled = env_enabled
        self._client = http_client

    async def verify(self, token: str | None, *, remote_ip: str, db_flag_enabled: bool) -> None:
        """Raise unless Cloudflare accepts the token; the env setting or the flag switch it off."""
        if not (self._env_enabled and db_flag_enabled):
            return
        if not token or not token.strip():
            raise _captcha_failed("Verification challenge token is required.")
        if not self._secret_key:
            logger.error("turnstile_secret_missing")
            raise _captcha_failed("Verification challenge could not be completed.")

        form = {"secret": self._secret_key, "response": token.strip(), "remoteip": remote_ip}
        try:
            response = await self._client.post(TURNSTILE_VERIFY_URL, data=form, timeout=5.0)
            response.raise_for_status()
            answer = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("turnstile_request_failed", error=type(exc).__name__)
            raise _captcha_failed() from exc

        if not isinstance(answer, dict) or answer.get("success") is not True:
            error_codes = answer.get("error-codes", []) if isinstance(answer, dict) else []
            logger.info("turnstile_rejected", error_codes=error_codes)
            raise _captcha_failed()
