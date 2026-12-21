"""LangGraph agent package for fast and detailed Wikipedia research (M5)."""

from wikiwoowoo.agent.detailed_graph import build_detailed_graph
from wikiwoowoo.agent.fast_graph import build_fast_graph
from wikiwoowoo.agent.runner import AgentRunner, build_default_agent_runner
from wikiwoowoo.agent.state import FLOW_VERSION, ResearchState
from wikiwoowoo.agent.tools import AgentDeps
from wikiwoowoo.agent.validator import (
    CitationSnapshot,
    ValidationResult,
    append_systemic_gaps,
    decide_terminal_status,
    validate_citations,
)

__all__ = [
    "FLOW_VERSION",
    "AgentDeps",
    "AgentRunner",
    "CitationSnapshot",
    "ResearchState",
    "ValidationResult",
    "append_systemic_gaps",
    "build_default_agent_runner",
    "build_detailed_graph",
    "build_fast_graph",
    "decide_terminal_status",
    "validate_citations",
]
