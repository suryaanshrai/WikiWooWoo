"""Strict structured-output schema rules (D-45, llm-providers.md §3.1)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class StrictLLMOutput(BaseModel):
    """Base Pydantic model for cross-provider ``json_schema`` structured outputs."""

    model_config = ConfigDict(extra="forbid")


def _walk_schema_for_unions(node: Any, path: str, problems: list[str]) -> None:
    if isinstance(node, dict):
        for bad_key in ("anyOf", "oneOf"):
            if bad_key in node:
                problems.append(f"{path}: contains disallowed '{bad_key}'")
        for key, value in node.items():
            _walk_schema_for_unions(value, f"{path}.{key}", problems)
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _walk_schema_for_unions(item, f"{path}[{idx}]", problems)


def _walk_object_required(node: Any, path: str, problems: list[str]) -> None:
    if not isinstance(node, dict):
        return
    if node.get("type") == "object" and "properties" in node:
        props = set(node["properties"].keys())
        required = set(node.get("required") or [])
        missing = sorted(props - required)
        if missing:
            problems.append(f"{path}: properties missing from 'required': {missing}")
        if node.get("additionalProperties") is not False:
            problems.append(f"{path}: must set additionalProperties=false (extra='forbid')")
    for key, value in node.items():
        if isinstance(value, dict):
            _walk_object_required(value, f"{path}.{key}", problems)
        elif isinstance(value, list):
            for idx, item in enumerate(value):
                if isinstance(item, dict):
                    _walk_object_required(item, f"{path}.{key}[{idx}]", problems)


def validate_structured_schema(model_cls: type[BaseModel]) -> list[str]:
    """Validate that a Pydantic output model satisfies cross-provider strict rules.

    Checks:
    1. ``extra='forbid'`` (``additionalProperties: false`` on all nested objects).
    2. Explicit ``title``.
    3. All fields required on the root and all nested objects (no optional defaults).
    4. No ``anyOf``/``oneOf`` constructs (OpenAI strict & Gemini ``$defs`` portability).
    """
    problems: list[str] = []
    if model_cls.model_config.get("extra") != "forbid":
        problems.append(f"{model_cls.__name__}: model_config must set extra='forbid'")
    schema = model_cls.model_json_schema()
    title = schema.get("title")
    if not isinstance(title, str) or not title.strip():
        problems.append(f"{model_cls.__name__}: schema must have a non-empty 'title'")

    _walk_object_required(schema, "$", problems)
    _walk_schema_for_unions(schema, "$", problems)
    return problems
