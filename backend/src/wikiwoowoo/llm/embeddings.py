"""Single collection EmbeddingClient (D-09, D-62, embeddings-benchmark-plan.md)."""

from __future__ import annotations

import math
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Literal, Protocol
from uuid import UUID

from wikiwoowoo.core.logging import get_logger

logger = get_logger(__name__)

DEFAULT_EMBEDDING_MODEL = "openai:text-embedding-3-small"
DEFAULT_EMBEDDING_DIMENSIONS = 1536
GEMINI_FULL_DIMENSIONS = 3072
MAX_BATCH_SIZE = 100
DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_RETRIES = 2


class EmbeddingError(RuntimeError):
    """Raised when embedding generation fails (no provider fallback per D-62)."""

    def __init__(self, message: str, *, reason: str = "embedding_unavailable") -> None:
        super().__init__(message)
        self.reason = reason


class EmbeddingBackend(Protocol):
    """Minimal protocol matching LangChain embedding clients (or test fakes)."""

    async def aembed_documents(
        self, texts: list[str], *args: Any, **kwargs: Any
    ) -> list[list[float]]: ...

    async def aembed_query(self, text: str, *args: Any, **kwargs: Any) -> list[float]: ...


UsageRecorder = Callable[..., Awaitable[None]]


def parse_embedding_model_id(model_id: str) -> tuple[Literal["openai", "google"], str]:
    """Parse ``provider:model`` string into ``(provider, model_name)``."""
    raw = model_id.strip()
    if ":" in raw:
        prov, name = raw.split(":", 1)
        prov_l = prov.strip().lower()
        name_s = name.strip()
        if prov_l in ("openai",):
            return "openai", name_s
        if prov_l in ("google", "google_genai", "gemini"):
            return "google", name_s
        raise ValueError(f"Unsupported embedding provider: {prov!r}")
    if raw.startswith("gemini"):
        return "google", raw
    return "openai", raw


def l2_normalize(vector: Sequence[float]) -> list[float]:
    """L2-normalize an embedding vector (required for truncated Gemini MRL dims)."""
    norm_sq = sum(float(x) * float(x) for x in vector)
    if norm_sq <= 0.0:
        raise ValueError("Cannot L2-normalize a zero-norm embedding vector")
    inv_norm = 1.0 / math.sqrt(norm_sq)
    return [float(x) * inv_norm for x in vector]


def _build_default_backend(
    *,
    provider: Literal["openai", "google"],
    model_name: str,
    dimensions: int,
    api_key: str | None,
    timeout_seconds: float,
    max_retries: int,
) -> EmbeddingBackend:
    if provider == "openai":
        from langchain_openai import OpenAIEmbeddings
        from pydantic import SecretStr

        kwargs: dict[str, Any] = {
            "model": model_name,
            "dimensions": dimensions,
            "timeout": timeout_seconds,
            "max_retries": max_retries,
        }
        if api_key:
            kwargs["api_key"] = SecretStr(api_key)
        return OpenAIEmbeddings(**kwargs)

    from langchain_google_genai import GoogleGenerativeAIEmbeddings
    from pydantic import SecretStr

    g_kwargs: dict[str, Any] = {
        "model": model_name,
        "output_dimensionality": dimensions,
        "request_timeout": timeout_seconds,
        "max_retries": max_retries,
    }
    if api_key:
        g_kwargs["google_api_key"] = SecretStr(api_key)
    backend: Any = GoogleGenerativeAIEmbeddings(**g_kwargs)
    return backend  # type: ignore[no-any-return]


class EmbeddingClient:
    """Batched embedding wrapper enforcing D-62 (no fallback, Gemini L2 renorm)."""

    def __init__(
        self,
        *,
        model_id: str = DEFAULT_EMBEDDING_MODEL,
        dimensions: int = DEFAULT_EMBEDDING_DIMENSIONS,
        api_key: str | None = None,
        backend: EmbeddingBackend | None = None,
        batch_size: int = MAX_BATCH_SIZE,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_retries: int = DEFAULT_MAX_RETRIES,
        usage_recorder: UsageRecorder | None = None,
    ) -> None:
        provider, model_name = parse_embedding_model_id(model_id)
        self._model_id = model_id
        self._provider = provider
        self._model_name = model_name
        self._dimensions = dimensions
        self._batch_size = max(1, min(MAX_BATCH_SIZE, batch_size))
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._usage_recorder = usage_recorder
        self._backend: EmbeddingBackend = (
            backend
            if backend is not None
            else _build_default_backend(
                provider=provider,
                model_name=model_name,
                dimensions=dimensions,
                api_key=api_key,
                timeout_seconds=timeout_seconds,
                max_retries=max_retries,
            )
        )

    @property
    def model_id(self) -> str:
        return self._model_id

    @property
    def provider(self) -> Literal["openai", "google"]:
        return self._provider

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def dimensions(self) -> int:
        return self._dimensions

    @property
    def _needs_l2_renorm(self) -> bool:
        return self._provider == "google" and self._dimensions < GEMINI_FULL_DIMENSIONS

    def _postprocess(self, vec: Sequence[float]) -> list[float]:
        if len(vec) != self._dimensions:
            raise EmbeddingError(f"Expected {self._dimensions}-dim embedding, got {len(vec)}")
        if self._needs_l2_renorm:
            try:
                return l2_normalize(vec)
            except ValueError as exc:
                raise EmbeddingError(str(exc)) from exc
        return [float(x) for x in vec]

    async def embed_documents(
        self,
        texts: Sequence[str],
        *,
        titles: Sequence[str] | None = None,
        run_id: UUID | None = None,
    ) -> list[list[float]]:
        """Embed document texts in batches of <= 100 (no provider fallback)."""
        if not texts:
            return []

        all_vectors: list[list[float]] = []
        start = time.monotonic()

        try:
            for offset in range(0, len(texts), self._batch_size):
                batch = list(texts[offset : offset + self._batch_size])
                kwargs: dict[str, Any] = {}
                if self._provider == "google":
                    kwargs["task_type"] = "RETRIEVAL_DOCUMENT"
                    kwargs["output_dimensionality"] = self._dimensions
                    if titles is not None:
                        kwargs["titles"] = list(titles[offset : offset + self._batch_size])
                vecs = await self._backend.aembed_documents(batch, **kwargs)
                if len(vecs) != len(batch):
                    raise EmbeddingError(
                        f"Embedding batch length mismatch: sent {len(batch)}, got {len(vecs)}"
                    )
                for vec in vecs:
                    all_vectors.append(self._postprocess(vec))
        except EmbeddingError:
            raise
        except Exception as exc:
            logger.warning(
                "embedding_documents_failed",
                provider=self._provider,
                model=self._model_name,
                count=len(texts),
                error_type=type(exc).__name__,
            )
            raise EmbeddingError(f"Embedding provider unavailable: {type(exc).__name__}") from exc

        latency_ms = int((time.monotonic() - start) * 1000)
        if self._usage_recorder is not None:
            await self._usage_recorder(
                run_id=run_id,
                stage="embed_chunks",
                provider=self._provider,
                model=self._model_name,
                input_count=len(texts),
                char_count=sum(len(t) for t in texts),
                latency_ms=latency_ms,
            )
        return all_vectors

    async def embed_query(
        self,
        text: str,
        *,
        run_id: UUID | None = None,
    ) -> list[float]:
        """Embed a single retrieval query (passes ``RETRIEVAL_QUERY`` on Gemini)."""
        start = time.monotonic()
        try:
            kwargs: dict[str, Any] = {}
            if self._provider == "google":
                kwargs["task_type"] = "RETRIEVAL_QUERY"
                kwargs["output_dimensionality"] = self._dimensions
            vec = await self._backend.aembed_query(text, **kwargs)
            processed = self._postprocess(vec)
        except EmbeddingError:
            raise
        except Exception as exc:
            logger.warning(
                "embedding_query_failed",
                provider=self._provider,
                model=self._model_name,
                error_type=type(exc).__name__,
            )
            raise EmbeddingError(f"Embedding query unavailable: {type(exc).__name__}") from exc

        latency_ms = int((time.monotonic() - start) * 1000)
        if self._usage_recorder is not None:
            await self._usage_recorder(
                run_id=run_id,
                stage="embed_query",
                provider=self._provider,
                model=self._model_name,
                input_count=1,
                char_count=len(text),
                latency_ms=latency_ms,
            )
        return processed
