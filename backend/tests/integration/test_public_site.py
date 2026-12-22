"""The web app and its public configuration, served by the API."""

from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path

import httpx
import pytest

from tests.integration.helpers import make_settings
from wikiwoowoo.api.app import create_app
from wikiwoowoo.api.routes import architecture

pytestmark = pytest.mark.integration


async def test_web_app_and_public_config_are_served(
    test_db_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html>spa</html>")
    (tmp_path / "assets" / "a.js").write_text("console.log(1)")
    (tmp_path.parent / "secret.txt").write_text("nope")
    monkeypatch.setenv("WK_STATIC_DIR", str(tmp_path))
    app = create_app(make_settings(test_db_url, REGISTRATION_MODE="open"))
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
            assert cfg == {"registration_mode": "open", "email_verification": True}


@pytest.mark.parametrize("built_frontend", [True, False])
async def test_architecture_pages_are_public(
    test_db_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, built_frontend: bool
) -> None:
    if built_frontend:
        (tmp_path / "index.html").write_text("<html>spa</html>")
    monkeypatch.setenv("WK_STATIC_DIR", str(tmp_path))
    app = create_app(make_settings(test_db_url))
    # The app is not started, so a page that needs the database would fail here.
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        index = await c.get("/architecture")
        assert "WikiWooWoo architecture" in index.text
        assert (await c.get("/architecture/")).text == index.text
        for url in ["/architecture", *re.findall(r'href="(/architecture/[^"]+)"', index.text)]:
            page = await c.get(url)
            assert page.status_code == 200, url
            assert page.headers["content-type"].startswith("text/html")
            assert page.headers["cache-control"] == "no-cache"
            assert not re.search(r"\[\[\w+\.\w+\]\]", page.text), f"{url}: viewer part missing"
            csp = page.headers["content-security-policy"]
            assert "default-src 'none'" in csp and "script-src 'unsafe-inline'" in csp
        assert (await c.get("/architecture/nope")).status_code == 404
        assert (await c.get("/architecture/..%5C..%5Capp")).status_code == 404
        assert not [p for p in app.openapi()["paths"] if p.startswith("/architecture")]
        assert "unsafe-inline" not in (await c.get("/v1/nope")).headers["content-security-policy"]


async def test_api_docs_may_load_their_scripts(test_db_url: str) -> None:
    app = create_app(make_settings(test_db_url))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        page = await c.get("/v1/docs")
        assert page.status_code == 200
        script_src = re.findall(r"script-src ([^;]+)", page.headers["content-security-policy"])[0]
        assert "unsafe" not in script_src
        for tag in re.findall(r"<script src=[^>]+>", page.text):
            assert 'integrity="sha384-' in tag
            assert re.findall(r'src="([^"]+)"', tag)[0] in script_src
        inline = re.findall(r"<script>(.+?)</script>", page.text, re.S)
        assert len(inline) == 1
        digest = base64.b64encode(hashlib.sha256(inline[0].encode()).digest()).decode()
        assert f"'sha256-{digest}'" in script_src
        assert (await c.get("/openapi.json")).json()["info"]["title"] == "WikiWooWoo API"


def test_diagram_sources_name_real_files_and_are_on_the_index() -> None:
    root = Path(__file__).resolve().parents[3]
    index = (architecture.PAGES / "index.html").read_text(encoding="utf-8")
    sources = {p.stem: p.read_text(encoding="utf-8") for p in root.glob("docs/diagrams/*.json")}
    assert set(re.findall(r'href="/architecture/([^"]+)"', index)) == set(sources)
    for name, source in sources.items():
        paths = re.findall(r'"path":\s*"([^"]+)"', source)
        assert paths, name
        # Both are added by docs/diagrams/build.py.
        page = (architecture.PAGES / f"{name}.html").read_text(encoding="utf-8")
        assert '<a href="/architecture"' in page, f"{name}: no link back to the index"
        assert not re.search(r">0\d / ", page), f"{name}: rows are numbered like steps"
        assert [p for p in paths if not (root / p).is_file()] == [], name
