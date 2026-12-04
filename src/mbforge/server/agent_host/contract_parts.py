"""Map engine message parts onto the typed web contract.

The engine owns a provider-neutral part vocabulary; the browser types a
discriminated contract. This is the one place the two vocabularies meet.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from mbforge.contracts import agent as contract
from mbforge.service.agent.updates import (
    EvidencePart,
    ImagePart,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolResultPart,
)


def contract_part(
    part: Any,
    *,
    text_transform: Callable[[str], str] | None = None,
) -> contract.MessagePart:
    if isinstance(part, TextPart):
        return contract.TextPart(
            type="text",
            text=text_transform(part.text) if text_transform else part.text,
        )
    if isinstance(part, ThinkingPart):
        return contract.ThinkingPart(type="thinking", text=part.text)
    if isinstance(part, ImagePart):
        return contract.ImagePart(
            type="image",
            mime_type=part.mime_type,
            data_base64=part.data_base64,
        )
    if isinstance(part, ToolCallPart):
        return contract.ToolCallPart(
            type="tool_call",
            call_id=part.call_id,
            tool=part.tool,
            args=part.arguments,
        )
    if isinstance(part, ToolResultPart):
        return contract.ToolResultPart(
            type="tool_result",
            call_id=part.call_id,
            ok=part.ok,
            payload=part.payload,
            truncated=part.truncated,
            duration_ms=part.duration_ms,
        )
    if isinstance(part, EvidencePart):
        return contract.EvidenceRefPart(
            type="evidence_ref",
            evidence_id=part.evidence_id,
        )
    msg = f"unsupported message part: {type(part).__name__}"
    raise ValueError(msg)


__all__ = ["contract_part"]
