"""Claim-row deduplicated article ingestion pipeline (ADR-010, NFR-2, D-51)."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.core.metrics import wk_article_reuse_total
from wikiwoowoo.db.repos import collection as collection_repo
from wikiwoowoo.indexing.chunker import chunk_sections
from wikiwoowoo.llm.embeddings import EmbeddingClient, EmbeddingError
from wikiwoowoo.sources.wikimedia import WikimediaClient, WikimediaError

logger = get_logger(__name__)

DEFAULT_LEASE_SECONDS = 120
DEFAULT_HEARTBEAT_SECONDS = 30.0
DEFAULT_WAIT_TIMEOUT_SECONDS = 60.0
DEFAULT_POLL_INTERVAL_SECONDS = 2.0

# Definitive failures are not re-fetched by waiting runs (D-34).
DEFINITIVE_FAILURE_REASONS = frozenset({"not_found", "disambiguation", "too_large"})


@dataclass(frozen=True, slots=True)
class IngestOutcome:
    """Outcome of ``IngestionPipeline.ensure_article``."""

    status: Literal["added", "reused", "failed", "skipped"]
    page_id: int
    title: str
    url: str
    rev_id: int | None = None
    reason: str | None = None
    chunk_count: int = 0
    truncated: bool = False
    waited: bool = False
    budget_consumed: bool = False


class IngestionPipeline:
    """Coordinates reuse, claim-row dedupe, waiting, fetch, chunk, embed, publish."""

    def __init__(
        self,
        *,
        pool: AsyncConnectionPool[psycopg.AsyncConnection[Any]],
        wikimedia: WikimediaClient,
        embeddings: EmbeddingClient,
        db_url: str | None = None,
        index_ttl: timedelta = timedelta(days=7),
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        heartbeat_seconds: float = DEFAULT_HEARTBEAT_SECONDS,
        wait_timeout_seconds: float = DEFAULT_WAIT_TIMEOUT_SECONDS,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
    ) -> None:
        self._pool = pool
        self._wikimedia = wikimedia
        self._embeddings = embeddings
        self._db_url = db_url
        self._index_ttl = index_ttl
        self._lease_seconds = lease_seconds
        self._heartbeat_seconds = heartbeat_seconds
        self._wait_timeout_seconds = wait_timeout_seconds
        self._poll_interval_seconds = poll_interval_seconds

    async def _heartbeat_loop(
        self,
        *,
        page_id: int,
        run_id: UUID,
        stop_event: asyncio.Event,
    ) -> None:
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=self._heartbeat_seconds)
                return
            except TimeoutError:
                pass
            try:
                async with self._pool.connection() as conn:
                    still_owned = await collection_repo.renew_article_lease(
                        conn,
                        page_id=page_id,
                        run_id=run_id,
                        lease_seconds=self._lease_seconds,
                    )
                    await conn.commit()
                    if not still_owned:
                        return
            except Exception:
                logger.warning(
                    "article_lease_heartbeat_failed", page_id=page_id, run_id=str(run_id)
                )

    async def _wait_for_owner(
        self,
        *,
        page_id: int,
        run_id: UUID,
        title: str,
        canonical_url: str,
        on_waiting: Callable[[int], Awaitable[None]] | None = None,
    ) -> tuple[
        Literal["reused", "definitive_fail", "retry", "timeout"],
        collection_repo.ArticleStatus | None,
    ]:
        if on_waiting is not None:
            await on_waiting(page_id)

        deadline = time.monotonic() + self._wait_timeout_seconds
        notify_conn: psycopg.AsyncConnection[Any] | None = None
        try:
            if self._db_url:
                try:
                    notify_conn = await psycopg.AsyncConnection.connect(
                        self._db_url, autocommit=True, row_factory=dict_row
                    )
                    await notify_conn.execute("LISTEN wk_article")
                except psycopg.Error:
                    if notify_conn is not None:
                        await notify_conn.close()
                        notify_conn = None

            while True:
                async with self._pool.connection() as conn:
                    # Status first: an article finishing between the reads is then reused below.
                    st = await collection_repo.get_article_status(conn, page_id)
                    reusable = await collection_repo.get_reusable_article(
                        conn, page_id=page_id, run_id=run_id, for_share=True
                    )
                    await conn.commit()
                if reusable is not None:
                    return "reused", reusable

                if st is not None:
                    if st.status == "failed":
                        if st.last_error in DEFINITIVE_FAILURE_REASONS:
                            return "definitive_fail", st
                        return "retry", st
                    if st.status == "purged":
                        return "retry", st
                    if st.status == "ready":
                        # Expired between polls; caller can re-claim.
                        return "retry", st

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return "timeout", st

                sleep_for = min(self._poll_interval_seconds, remaining)
                if notify_conn is not None:
                    try:
                        async with asyncio.timeout(sleep_for):
                            async for notify in notify_conn.notifies():
                                if notify.payload == str(page_id):
                                    break
                    except TimeoutError:
                        pass
                    except psycopg.Error:
                        await asyncio.sleep(sleep_for)
                else:
                    await asyncio.sleep(sleep_for)
        finally:
            if notify_conn is not None:
                await notify_conn.close()

    async def ensure_article(
        self,
        *,
        run_id: UUID,
        page_id: int,
        rev_id: int,
        title: str,
        canonical_url: str,
        length_bytes: int | None = None,
        reserve_fetch: Callable[[], Awaitable[bool]] | None = None,
        settle_fetch: Callable[[bool, str | None], Awaitable[None]] | None = None,
        on_waiting: Callable[[int], Awaitable[None]] | None = None,
    ) -> IngestOutcome:
        """Reuse an unexpired article or ingest it exactly once across concurrent runs."""
        # 1. Fast reuse check (FOR SHARE + run_articles link in same short tx)
        async with self._pool.connection() as conn:
            reusable = await collection_repo.get_reusable_article(
                conn, page_id=page_id, run_id=run_id, for_share=True
            )
            await conn.commit()
        if reusable is not None:
            wk_article_reuse_total.labels(outcome="reused").inc()
            return IngestOutcome(
                status="reused",
                page_id=reusable.page_id,
                title=reusable.title,
                url=reusable.canonical_url,
                rev_id=reusable.rev_id,
                chunk_count=reusable.chunk_count or 0,
                truncated=reusable.truncated,
                budget_consumed=False,
            )

        # 2. Claim loop (allows one re-claim if a previous owner failed transiently)
        waited = False
        for attempt_idx in range(2):
            async with self._pool.connection() as conn:
                claimed = await collection_repo.try_claim_article(
                    conn,
                    page_id=page_id,
                    title=title,
                    canonical_url=canonical_url,
                    run_id=run_id,
                    lease_seconds=self._lease_seconds,
                )
                await conn.commit()

            if not claimed:
                waited = True
                wait_res, st = await self._wait_for_owner(
                    page_id=page_id,
                    run_id=run_id,
                    title=title,
                    canonical_url=canonical_url,
                    on_waiting=on_waiting,
                )
                if wait_res == "reused" and st is not None:
                    wk_article_reuse_total.labels(outcome="waited_reused").inc()
                    return IngestOutcome(
                        status="reused",
                        page_id=st.page_id,
                        title=st.title,
                        url=st.canonical_url,
                        rev_id=st.rev_id,
                        chunk_count=st.chunk_count or 0,
                        truncated=st.truncated,
                        waited=True,
                        budget_consumed=False,
                    )
                if wait_res == "definitive_fail" and st is not None:
                    reason = st.last_error or "upstream_error"
                    async with self._pool.connection() as conn:
                        await collection_repo.link_run_article(
                            conn,
                            run_id=run_id,
                            page_id=page_id,
                            relation="failed",
                            title=title,
                            url=canonical_url,
                            rev_id=rev_id,
                            reason=reason,
                        )
                        await conn.commit()
                    return IngestOutcome(
                        status="failed",
                        page_id=page_id,
                        title=title,
                        url=canonical_url,
                        rev_id=rev_id,
                        reason=reason,
                        waited=True,
                        budget_consumed=False,
                    )
                if wait_res == "timeout":
                    return IngestOutcome(
                        status="failed",
                        page_id=page_id,
                        title=title,
                        url=canonical_url,
                        rev_id=rev_id,
                        reason="waiting_timeout",
                        waited=True,
                        budget_consumed=False,
                    )
                # wait_res == "retry" -> loop around and try to claim once
                if attempt_idx == 1:
                    return IngestOutcome(
                        status="failed",
                        page_id=page_id,
                        title=title,
                        url=canonical_url,
                        rev_id=rev_id,
                        reason="upstream_error",
                        waited=True,
                        budget_consumed=False,
                    )
                continue

            # 3. Won claim: reserve fetch unit before download
            stop_hb = asyncio.Event()
            hb_task = asyncio.create_task(
                self._heartbeat_loop(page_id=page_id, run_id=run_id, stop_event=stop_hb)
            )
            budget_reserved = False
            try:
                if reserve_fetch is not None:
                    budget_reserved = await reserve_fetch()
                    if not budget_reserved:
                        async with self._pool.connection() as conn:
                            await collection_repo.mark_article_failed(
                                conn, page_id=page_id, run_id=run_id, reason="budget_exhausted"
                            )
                            await conn.commit()
                        return IngestOutcome(
                            status="skipped",
                            page_id=page_id,
                            title=title,
                            url=canonical_url,
                            rev_id=rev_id,
                            reason="budget_exhausted",
                            waited=waited,
                            budget_consumed=False,
                        )
                else:
                    budget_reserved = True

                fetch_res = await self._wikimedia.fetch_article(
                    page_id=page_id,
                    rev_id=rev_id,
                    title=title,
                    canonical_url=canonical_url,
                    length_bytes=length_bytes,
                    run_id=run_id,
                )

                chunk_out = await asyncio.to_thread(chunk_sections, fetch_res.article.sections)
                if not chunk_out.chunks:
                    raise WikimediaError("empty_content", "Article produced zero chunks")

                texts = [
                    f"{c.context_prefix}\n\n{c.text}" if c.context_prefix else c.text
                    for c in chunk_out.chunks
                ]
                titles = [fetch_res.article.title for _ in chunk_out.chunks]
                vectors = await self._embeddings.embed_documents(
                    texts, titles=titles, run_id=run_id
                )

                writes = [
                    collection_repo.ChunkWrite(
                        section_index=c.section_index,
                        ordinal=c.ordinal,
                        context_prefix=c.context_prefix,
                        text=c.text,
                        token_count=c.token_count,
                        embedding=vec,
                    )
                    for c, vec in zip(chunk_out.chunks, vectors, strict=True)
                ]

                async with self._pool.connection() as conn:
                    published = await collection_repo.publish_article(
                        conn,
                        article=fetch_res.article,
                        sections=fetch_res.article.sections,
                        chunks=writes,
                        raw_html=fetch_res.raw_html,
                        embedding_model=self._embeddings.model_id,
                        run_id=run_id,
                        index_ttl=self._index_ttl,
                        truncated=chunk_out.truncated,
                    )
                    await conn.commit()

                if not published:
                    if settle_fetch is not None:
                        await settle_fetch(False, "lease_lost")
                    return IngestOutcome(
                        status="failed",
                        page_id=page_id,
                        title=title,
                        url=canonical_url,
                        rev_id=rev_id,
                        reason="lease_lost",
                        waited=waited,
                        budget_consumed=budget_reserved,
                    )

                if settle_fetch is not None:
                    await settle_fetch(True, None)
                wk_article_reuse_total.labels(outcome="fetched").inc()
                return IngestOutcome(
                    status="added",
                    page_id=fetch_res.article.page_id,
                    title=fetch_res.article.title,
                    url=fetch_res.article.canonical_url,
                    rev_id=fetch_res.article.rev_id,
                    chunk_count=len(writes),
                    truncated=bool(fetch_res.article.truncated or chunk_out.truncated),
                    waited=waited,
                    budget_consumed=budget_reserved,
                )
            except (WikimediaError, EmbeddingError) as exc:
                reason = exc.reason if isinstance(exc, WikimediaError) else "embedding_unavailable"
                async with self._pool.connection() as conn:
                    await collection_repo.mark_article_failed(
                        conn, page_id=page_id, run_id=run_id, reason=reason
                    )
                    await collection_repo.link_run_article(
                        conn,
                        run_id=run_id,
                        page_id=page_id,
                        relation="failed",
                        title=title,
                        url=canonical_url,
                        rev_id=rev_id,
                        reason=reason,
                    )
                    await conn.commit()
                if settle_fetch is not None and budget_reserved:
                    await settle_fetch(False, reason)
                return IngestOutcome(
                    status="failed",
                    page_id=page_id,
                    title=title,
                    url=canonical_url,
                    rev_id=rev_id,
                    reason=reason,
                    waited=waited,
                    budget_consumed=budget_reserved,
                )
            except Exception as exc:
                logger.exception(
                    "article_ingest_unexpected_error",
                    page_id=page_id,
                    run_id=str(run_id),
                    error_type=type(exc).__name__,
                )
                async with self._pool.connection() as conn:
                    await collection_repo.mark_article_failed(
                        conn, page_id=page_id, run_id=run_id, reason="upstream_error"
                    )
                    await conn.commit()
                if settle_fetch is not None and budget_reserved:
                    await settle_fetch(False, "upstream_error")
                return IngestOutcome(
                    status="failed",
                    page_id=page_id,
                    title=title,
                    url=canonical_url,
                    rev_id=rev_id,
                    reason="upstream_error",
                    waited=waited,
                    budget_consumed=budget_reserved,
                )
            finally:
                stop_hb.set()
                hb_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await hb_task

        return IngestOutcome(
            status="failed",
            page_id=page_id,
            title=title,
            url=canonical_url,
            rev_id=rev_id,
            reason="upstream_error",
            waited=waited,
            budget_consumed=False,
        )
