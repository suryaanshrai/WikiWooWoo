"""What the graph steps need to do their work; one instance serves the whole worker."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from wikiwoowoo.core.config import Settings
from wikiwoowoo.indexing.pipeline import IngestionPipeline
from wikiwoowoo.llm.embeddings import EmbeddingClient
from wikiwoowoo.llm.gateway import ModelGateway
from wikiwoowoo.llm.tracing import LangfuseTracer
from wikiwoowoo.retrieval.strategies import Retriever
from wikiwoowoo.sources.wikimedia import WikimediaClient


@dataclass(slots=True)
class AgentDeps:
    pool: Any
    wikimedia: WikimediaClient
    ingestion: IngestionPipeline
    embeddings: EmbeddingClient
    retriever_fast: Retriever
    retriever_detailed: Retriever
    gateway: ModelGateway
    settings: Settings
    tracer: LangfuseTracer | None = None
    checkpointer: Any | None = None
