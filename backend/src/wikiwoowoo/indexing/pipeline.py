"""Puts an article into the collection once, however many runs want it at the same time."""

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
from wikiwoowoo.sources.wiki_http import WikimediaError
from wikiwoowoo.sources.wikimedia import WikimediaClient

logger = get_logger(__name__)

LEASE_SECONDS = 120
HEARTBEAT_SECONDS = 30.0
DEFAULT_WAIT_TIMEOUT_SECONDS = 60.0
DEFAULT_POLL_INTERVAL_SECONDS = 2.0

# Trying again cannot help, so waiting runs do not fetch the article either.
DEFINITIVE_FAILURE_REASONS = frozenset({"not_found", "disambiguation", "too_large"})


@dataclass(frozen=True, slots=True)
class IngestOutcome:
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


@dataclass(slots=True)
class _Job:
    run_id: UUID
    page_id: int
    rev_id: int
    title: str
    canonical_url: str
    length_bytes: int | None
    waited: bool = False

    def outcome(
        self, status: Literal["failed", "skipped"], reason: str, *, budget_consumed: bool = False
    ) -> IngestOutcome:
        return IngestOutcome(
            status=status,
            page_id=self.page_id,
            title=self.title,
            url=self.canonical_url,
            rev_id=self.rev_id,
            reason=reason,
            waited=self.waited,
            budget_consumed=budget_consumed,
        )


def _reused(article: collection_repo.ArticleStatus, *, waited: bool = False) -> IngestOutcome:
    return IngestOutcome(
        status="reused",
        page_id=article.page_id,
        title=article.title,
        url=article.canonical_url,
        rev_id=article.rev_id,
        chunk_count=article.chunk_count or 0,
        truncated=article.truncated,
        waited=waited,
    )


class IngestionPipeline:
    def __init__(
        self,
        *,
        pool: AsyncConnectionPool[psycopg.AsyncConnection[Any]],
        wikimedia: WikimediaClient,
        embeddings: EmbeddingClient,
        db_url: str | None = None,
        index_ttl: timedelta = timedelta(days=7),
        wait_timeout_seconds: float = DEFAULT_WAIT_TIMEOUT_SECONDS,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
    ) -> None:
        self._pool = pool
        self._wikimedia = wikimedia
        self._embeddings = embeddings
        self._db_url = db_url
        self._index_ttl = index_ttl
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
                await asyncio.wait_for(stop_event.wait(), timeout=HEARTBEAT_SECONDS)
                return
            except TimeoutError:
                pass
            try:
                async with self._pool.connection() as conn:
                    still_owned = await collection_repo.renew_article_lease(
                        conn,
                        page_id=page_id,
                        run_id=run_id,
                        lease_seconds=LEASE_SECONDS,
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
                        conn, page_id=page_id, run_id=run_id
                    )
                    await conn.commit()
                if reusable is not None:
                    return "reused", reusable

                if st is not None:
                    if st.status == "failed":
                        if st.last_error in DEFINITIVE_FAILURE_REASONS:
                            return "definitive_fail", st
                        return "retry", st
                    if st.status in ("purged", "ready"):
                        # "ready" here means it expired between two polls: claim it again.
                        return "retry", st
                    if st.status == "ingesting" and st.lease_lapsed:
                        # The owner died without releasing its claim.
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
        """Reuse the article if it is fresh; else download it, or wait for the run that does."""
        async with self._pool.connection() as conn:
            reusable = await collection_repo.get_reusable_article(
                conn, page_id=page_id, run_id=run_id
            )
            await conn.commit()
        if reusable is not None:
            wk_article_reuse_total.labels(outcome="reused").inc()
            return _reused(reusable)

        job = _Job(run_id, page_id, rev_id, title, canonical_url, length_bytes)
        # Claim again once if the run we waited for failed for a reason that may pass.
        for _attempt in range(2):
            if await self._claim(job):
                return await self._download(job, reserve_fetch, settle_fetch)
            job.waited = True
            result, article = await self._wait_for_owner(
                page_id=page_id, run_id=run_id, on_waiting=on_waiting
            )
            if result == "reused" and article is not None:
                wk_article_reuse_total.labels(outcome="waited_reused").inc()
                return _reused(article, waited=True)
            if result == "definitive_fail" and article is not None:
                return await self._fail(job, article.last_error or "upstream_error")
            if result == "timeout":
                return await self._fail(job, "waiting_timeout")
        return await self._fail(job, "upstream_error")

    async def _claim(self, job: _Job) -> bool:
        async with self._pool.connection() as conn:
            claimed = await collection_repo.try_claim_article(
                conn,
                page_id=job.page_id,
                title=job.title,
                canonical_url=job.canonical_url,
                run_id=job.run_id,
                lease_seconds=LEASE_SECONDS,
            )
            await conn.commit()
        return claimed

    async def _download(
        self,
        job: _Job,
        reserve_fetch: Callable[[], Awaitable[bool]] | None,
        settle_fetch: Callable[[bool, str | None], Awaitable[None]] | None,
    ) -> IngestOutcome:
        """Fetch, index and publish the claimed article, and settle the budget either way."""
        reserved = False

        async def fail(reason: str) -> IngestOutcome:
            outcome = await self._fail(job, reason, budget_consumed=reserved)
            if settle_fetch is not None and reserved:
                await settle_fetch(False, reason)
            return outcome

        stop_heartbeat = asyncio.Event()
        heartbeat = asyncio.create_task(
            self._heartbeat_loop(page_id=job.page_id, run_id=job.run_id, stop_event=stop_heartbeat)
        )
        try:
            reserved = reserve_fetch is None or await reserve_fetch()
            if not reserved:
                await self._release_claim(job.page_id, job.run_id, "budget_exhausted")
                return job.outcome("skipped", "budget_exhausted")
            outcome = await self._fetch_and_publish(job)
            if outcome is None:
                return await fail("lease_lost")
            if settle_fetch is not None:
                await settle_fetch(True, None)
            wk_article_reuse_total.labels(outcome="fetched").inc()
            return outcome
        except WikimediaError as exc:
            return await fail(exc.reason)
        except EmbeddingError:
            return await fail("embedding_unavailable")
        except asyncio.CancelledError:
            # Run cancelled or worker shutting down: let waiting runs take over now.
            with contextlib.suppress(Exception):
                await self._release_claim(job.page_id, job.run_id, "cancelled")
            raise
        except Exception as exc:
            logger.exception(
                "article_ingest_unexpected_error",
                page_id=job.page_id,
                run_id=str(job.run_id),
                error_type=type(exc).__name__,
            )
            return await fail("upstream_error")
        finally:
            stop_heartbeat.set()
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat

    async def _fetch_and_publish(self, job: _Job) -> IngestOutcome | None:
        """Return ``None`` if another run has taken over the claim in the meantime."""
        fetched = await self._wikimedia.fetch_article(
            page_id=job.page_id,
            rev_id=job.rev_id,
            title=job.title,
            canonical_url=job.canonical_url,
            length_bytes=job.length_bytes,
            run_id=job.run_id,
        )
        article = fetched.article
        chunked = await asyncio.to_thread(chunk_sections, article.sections)
        if not chunked.chunks:
            raise WikimediaError("empty_content", "Article produced zero chunks")
        vectors = await self._embeddings.embed_documents(
            [
                f"{c.context_prefix}\n\n{c.text}" if c.context_prefix else c.text
                for c in chunked.chunks
            ],
            titles=[article.title] * len(chunked.chunks),
            run_id=job.run_id,
        )
        chunks = [
            collection_repo.ChunkWrite(
                section_index=c.section_index,
                ordinal=c.ordinal,
                context_prefix=c.context_prefix,
                text=c.text,
                token_count=c.token_count,
                embedding=vector,
            )
            for c, vector in zip(chunked.chunks, vectors, strict=True)
        ]
        async with self._pool.connection() as conn:
            published = await collection_repo.publish_article(
                conn,
                article=article,
                sections=article.sections,
                chunks=chunks,
                raw_html=fetched.raw_html,
                embedding_model=self._embeddings.model_id,
                run_id=job.run_id,
                index_ttl=self._index_ttl,
                truncated=chunked.truncated,
            )
            await conn.commit()
        if not published:
            return None
        return IngestOutcome(
            status="added",
            page_id=article.page_id,
            title=article.title,
            url=article.canonical_url,
            rev_id=article.rev_id,
            chunk_count=len(chunks),
            truncated=article.truncated or chunked.truncated,
            waited=job.waited,
            budget_consumed=True,
        )

    async def _fail(
        self, job: _Job, reason: str, *, budget_consumed: bool = False
    ) -> IngestOutcome:
        """Release the claim if this run holds it, and record the visible outcome."""
        async with self._pool.connection() as conn:
            await collection_repo.mark_article_failed(
                conn, page_id=job.page_id, run_id=job.run_id, reason=reason
            )
            await collection_repo.link_run_article(
                conn,
                run_id=job.run_id,
                page_id=job.page_id,
                relation="failed",
                title=job.title,
                url=job.canonical_url,
                rev_id=job.rev_id,
                reason=reason,
            )
            await conn.commit()
        return job.outcome("failed", reason, budget_consumed=budget_consumed)

    async def _release_claim(self, page_id: int, run_id: UUID, reason: str) -> None:
        async with self._pool.connection() as conn:
            await collection_repo.mark_article_failed(
                conn, page_id=page_id, run_id=run_id, reason=reason
            )
            await conn.commit()
