"""The public architecture pages: an index and one self-contained HTML file per diagram."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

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


@router.get("")
@router.get("/")
@router.get("/{name}")
async def architecture_page(name: str = "index") -> FileResponse:
    # Compared with the names that exist, so a request can never form a path.
    if name not in {page.stem for page in PAGES.glob("*.html")}:
        raise HTTPException(status_code=404)
    # "no-cache" lets browsers keep a page but ask first, so nobody sees an outdated diagram.
    headers = {"Content-Security-Policy": PAGE_CSP, "Cache-Control": "no-cache"}
    return FileResponse(PAGES / f"{name}.html", headers=headers)
