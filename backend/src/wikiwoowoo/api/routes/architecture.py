"""The public architecture pages: an index and one page per diagram."""

from __future__ import annotations

from functools import cache
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse

router = APIRouter(prefix="/architecture", include_in_schema=False)

PAGES = Path(__file__).resolve().parents[2] / "templates" / "architecture"

# The pages carry their script and style inline, and may not load or send anything.
PAGE_CSP = (
    "default-src 'none'; "
    "script-src 'unsafe-inline'; "
    "style-src 'unsafe-inline'; "
    "img-src data: blob:; "
    "font-src data:; "
    "base-uri 'none'; "
    "frame-ancestors 'none'; "
    "form-action 'none'"
)


@cache
def _pages() -> dict[str, str]:
    """Every page by name, with the viewer that all diagrams share put back into it."""
    viewer = {f"[[{part.name}]]": part.read_text("utf-8") for part in (PAGES / "viewer").iterdir()}
    pages = {}
    for path in PAGES.glob("*.html"):
        html = path.read_text("utf-8")
        for mark, text in viewer.items():
            html = html.replace(mark, text)
        pages[path.stem] = html
    return pages


@router.get("")
@router.get("/")
@router.get("/{name}")
def architecture_page(name: str = "index") -> HTMLResponse:
    # Looked up among the pages that exist, so a request can never form a path.
    html = _pages().get(name)
    if html is None:
        raise HTTPException(status_code=404)
    # "no-cache" lets browsers keep a page but ask first, so nobody sees an outdated diagram.
    headers = {"Content-Security-Policy": PAGE_CSP, "Cache-Control": "no-cache"}
    return HTMLResponse(html, headers=headers)
