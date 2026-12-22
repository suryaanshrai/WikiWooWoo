"""Saved runs only continue in the graph that wrote them."""

from __future__ import annotations

import hashlib
from typing import Any, cast

import pytest

from wikiwoowoo.agent.detailed_graph import build_detailed_graph
from wikiwoowoo.agent.fast_graph import build_fast_graph
from wikiwoowoo.agent.state import FLOW_VERSION, ResearchState

pytestmark = pytest.mark.unit

RELEASED = (4, "c6785d3c66e6")


def test_changed_graph_or_state_needs_a_new_flow_version() -> None:
    parts: list[Any] = [sorted(ResearchState.__annotations__)]
    for build in (build_fast_graph, build_detailed_graph):
        graph = build(cast(Any, None), checkpointer=None).builder
        routes = [(n, sorted(r.ends)) for n, by in graph.branches.items() for r in by.values()]
        parts += [sorted(graph.nodes), sorted(graph.edges), sorted(routes)]
    shape = hashlib.sha256(repr(parts).encode()).hexdigest()[:12]
    assert (FLOW_VERSION, shape) == RELEASED, (
        "The steps of a graph or the keys of ResearchState changed, so runs saved before the "
        "deploy cannot continue. Raise FLOW_VERSION in agent/state.py by one, then set RELEASED "
        f"to (the new version, {shape!r})."
    )
