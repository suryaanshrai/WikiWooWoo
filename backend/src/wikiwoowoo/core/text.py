"""Cleaning of text that comes from users, models and web pages."""

from __future__ import annotations

import unicodedata


def strip_control_chars(text: str) -> str:
    """Drop control characters and broken emoji but keep tabs and line breaks."""
    # Postgres stores neither a null character nor half of a surrogate pair.
    return "".join(
        ch
        for ch in text
        if ch in "\t\n\r" or (ch >= " " and ch != "\x7f" and not "\ud800" <= ch <= "\udfff")
    )


def clean_user_text(text: str) -> str:
    return unicodedata.normalize("NFC", strip_control_chars(text)).strip()


def one_line(text: str) -> str:
    """Line breaks and tabs become spaces, so that words do not join."""
    return strip_control_chars(" ".join(text.split())).strip()
