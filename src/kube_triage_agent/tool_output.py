"""Rendering of tool results as redacted, size limited text for an LLM or a terminal.

Every tool result passes through render_tool_output before it leaves the agent. The
function redacts sensitive values and truncates the text to a maximum size so that one
noisy result cannot flood the model context.
"""

import json
from typing import Literal

from pydantic import BaseModel

from kube_triage_agent.redact import DEFAULT_REDACTOR, Redactor


def truncation_marker(removed: int) -> str:
    return f"[truncated {removed} characters]"


def truncate_text(text: str, max_chars: int, *, keep: Literal["head", "tail"] = "head") -> str:
    """Shorten text to at most max_chars characters and mark what was removed.

    With keep="head" the beginning of the text is kept. With keep="tail" the end is kept
    and the text starts at a line boundary, which suits logs where the latest lines
    matter most.
    """
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text

    # Reserve room for the marker, sized for the largest possible removed count.
    reserved = len(truncation_marker(len(text))) + 1
    budget = max(max_chars - reserved, 0)
    if keep == "head":
        kept = text[:budget]
        return f"{kept}\n{truncation_marker(len(text) - len(kept))}"[:max_chars]

    kept = text[len(text) - budget :] if budget else ""
    newline = kept.find("\n")
    if 0 <= newline < len(kept) - 1:
        kept = kept[newline + 1 :]
    return f"{truncation_marker(len(text) - len(kept))}\n{kept}"[-max_chars:]


def render_tool_output(
    result: BaseModel,
    *,
    max_chars: int,
    redactor: Redactor = DEFAULT_REDACTOR,
    indent: int | None = None,
) -> str:
    """Serialize a tool result to JSON, redact it, and truncate it to max_chars."""
    data = redactor.redact_data(result.model_dump(mode="json", exclude_none=True))
    text = json.dumps(data, indent=indent, ensure_ascii=False)
    return truncate_text(text, max_chars)
