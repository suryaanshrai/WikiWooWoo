"""Renders the emails. Every email has an HTML and a plain text version."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

_env = Environment(
    loader=FileSystemLoader(Path(__file__).resolve().parents[1] / "templates" / "emails"),
    autoescape=select_autoescape(("html.j2",)),
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)


def render_email(template: str, **context: Any) -> tuple[str, str]:
    """Return the plain text and the HTML body."""
    return (
        _env.get_template(f"{template}.txt.j2").render(context),
        _env.get_template(f"{template}.html.j2").render(context),
    )
