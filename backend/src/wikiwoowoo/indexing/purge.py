"""7-day TTL purge job and single-article purge helper (D-51, D-70, FR-20)."""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from wikiwoowoo.core.logging import get_logger
from wikiwoowoo.db.repos.collection import purge_expired_batch, purge_single_article

logger = get_logger(__name__)


async def purge_expired_articles(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    *,
    batch_size: int = 100,
) -> int:
    """Purge all expired ready articles (excluding active runs) in batches of ``batch_size``."""
    total = 0
    while True:
        async with pool.connection() as conn:
            purged = await purge_expired_batch(conn, batch_size=batch_size)
            await conn.commit()
        total += purged
        if purged < batch_size:
            break
    if total > 0:
        logger.info("collection_ttl_purge_completed", purged_count=total, batch_size=batch_size)
    return total


async def purge_article(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    page_id: int,
) -> str:
    """Purge a single article while respecting active run links."""
    async with pool.connection() as conn:
        outcome = await purge_single_article(conn, page_id)
        await conn.commit()
    return outcome
