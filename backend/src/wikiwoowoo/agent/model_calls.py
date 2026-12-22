"""The one way a graph step calls a model."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from decimal import Decimal

from langchain_core.messages import BaseMessage
from pydantic import BaseModel

from wikiwoowoo.agent.deps import AgentDeps
from wikiwoowoo.agent.state import ResearchState
from wikiwoowoo.llm.gateway import GatewayResult


async def call_model[T: BaseModel](
    deps: AgentDeps,
    state: ResearchState,
    *,
    stage: str,
    schema: type[T],
    messages: Sequence[BaseMessage],
    call_key: str,
    answering: bool = False,
) -> GatewayResult[T]:
    """Call one model stage; research calls leave enough of the cost cap for the answer."""
    return await deps.gateway.invoke_structured(
        stage=stage,
        schema=schema,
        messages=messages,
        mode=state["mode"],
        run_id=uuid.UUID(state["run_id"]),
        call_key=call_key,
        preset_id=state["preset_id"],
        is_pre_write=not answering,
        cost_cap_usd=Decimal(str(deps.settings.RUN_COST_CAP_USD)),
    )
