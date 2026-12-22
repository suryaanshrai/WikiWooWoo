"""The web app and its public configuration, served by the API."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from tests.integration.helpers import make_settings
from wikiwoowoo.api.app import create_app

pytestmark = pytest.mark.integration


async def test_web_app_and_public_config_are_served(
    test_db_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html>spa</html>")
    (tmp_path / "assets" / "a.js").write_text("console.log(1)")
    (tmp_path.parent / "secret.txt").write_text("nope")
    monkeypatch.setenv("WK_STATIC_DIR", str(tmp_path))
    settings = make_settings(
        test_db_url, CAPTCHA_ENABLED=True, TURNSTILE_SITE_KEY="site-key-1", REGISTRATION_MODE="open"
    )
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as c:
            assert "spa" in (await c.get("/chats/abc")).text
            assert (await c.get("/assets/a.js")).text == "console.log(1)"
            assert (await c.get("/healthz")).json()["status"] == "ok"
            assert (await c.get("/v1/nope")).status_code == 404
            assert "spa" in (await c.get("/%2e%2e/secret.txt")).text  # no traversal
            cfg = (await c.get("/v1/config")).json()
            assert cfg == {
                "turnstile_site_key": "site-key-1",
                "registration_mode": "open",
                "email_verification": True,
            }
