"""The API reference: Swagger UI from a CDN, locked to one version by checksums."""

from __future__ import annotations

import base64
import hashlib

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter(include_in_schema=False)

SWAGGER = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0/"
CSS_SHA = "sha384-z/AtSaOHGn5MJ5auAHXUypohywlIWLBZo1jeGmhdpVIbCnFhxAH92cwdV41oyINc"
JS_SHA = "sha384-fUpRgC19yPykTqzdrUbdAg8NTiu16NEKf9U12J+IJWCg8/1mEI8f2+PEIz60Wyd+"

START = "SwaggerUIBundle({url: '/openapi.json', dom_id: '#swagger-ui', deepLinking: true})"
START_SHA = base64.b64encode(hashlib.sha256(START.encode()).digest()).decode()

PAGE = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>WikiWooWoo API</title>
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="stylesheet" href="{SWAGGER}swagger-ui.css" integrity="{CSS_SHA}" crossorigin="anonymous">
</head>
<body>
<div id="swagger-ui"></div>
<script src="{SWAGGER}swagger-ui-bundle.js" integrity="{JS_SHA}" crossorigin="anonymous"></script>
<script>{START}</script>
</body>
</html>
"""

# Swagger UI sets styles inline. Scripts may only be the ones named here.
PAGE_CSP = (
    "default-src 'none'; "
    f"script-src {SWAGGER}swagger-ui-bundle.js 'sha256-{START_SHA}'; "
    f"style-src {SWAGGER}swagger-ui.css 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "base-uri 'none'; "
    "frame-ancestors 'none'; "
    "form-action 'none'"
)


@router.get("/v1/docs")
async def api_docs_page() -> HTMLResponse:
    return HTMLResponse(PAGE, headers={"Content-Security-Policy": PAGE_CSP})
