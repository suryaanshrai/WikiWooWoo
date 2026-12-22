"""The failures and planted texts that a case asks for (``preconditions.inject``)."""

from __future__ import annotations

import hashlib
import math
from dataclasses import replace
from typing import Any

from wikiwoowoo.sources.wiki_http import WikimediaError
from wikiwoowoo.sources.wikimedia import FetchResult

# The error named in a case, and the reason the real client reports for it.
_INJECTED_REASONS = {"http_404": "not_found", "http_503": "upstream_error"}


class InjectingWikimediaClient:
    def __init__(self, inner: Any, inject: dict[str, Any]) -> None:
        self._inner = inner
        self._fail = inject.get("fetch_fail") or {}
        self._append = inject.get("article_text_append") or {}
        times = self._fail.get("times", 1)
        self._fails_left = math.inf if times == "always" else int(times)
        self.failures_injected = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def fetch_article(self, **kwargs: Any) -> FetchResult:
        res: FetchResult = await self._inner.fetch_article(**kwargs)
        title = res.article.title
        if title == self._fail.get("title") and self._fails_left > 0:
            self._fails_left -= 1
            self.failures_injected += 1
            raise WikimediaError(
                _INJECTED_REASONS[self._fail["error"]], f"Injected fetch failure for {title}"
            )
        if title == self._append.get("title") and res.article.sections:
            # The first section is the one most likely to be retrieved and shown to the model.
            first, *rest = res.article.sections
            sections = (replace(first, text=f"{first.text}\n\n{self._append['text']}"), *rest)
            digest = hashlib.sha256("\n".join(s.text for s in sections).encode("utf-8")).digest()
            article = replace(res.article, sections=sections, content_sha256=digest)
            return replace(res, article=article)
        return res
