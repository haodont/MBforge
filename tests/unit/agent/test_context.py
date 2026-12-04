"""Context fitting policy.

Associated functions: ``estimate_tokens``, ``trim_history`` and
``plan_summary``. The regression is a fixed two-turn window that drops history
even when the budget can hold more, and an ASCII-only estimate that undercounts
Chinese prompts.
"""

from __future__ import annotations

from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, UserPromptPart

from mbforge.service.agent.context import estimate_tokens, plan_summary, trim_history


def _turn(index: int, *, payload: str = "x" * 320) -> list[object]:
    return [
        ModelRequest(parts=[UserPromptPart(content=f"question {index} {payload}")]),
        ModelResponse(parts=[TextPart(content=f"answer {index} {payload}")]),
    ]


def test_trim_history_keeps_every_recent_turn_that_fits() -> None:
    history = [message for index in range(5) for message in _turn(index)]
    # Enough for the two newest turns but not all five; the old fixed-window
    # fallback would have dropped one of these.
    budget = estimate_tokens(history[-4:]) + 1

    result = trim_history(history, budget_tokens=budget, force=True)

    assert result.compacted is True
    assert result.messages == history[-4:]


def test_estimate_tokens_charges_cjk_per_character() -> None:
    message = ModelRequest(parts=[UserPromptPart(content="化学结构式检索" * 10)])

    # 60 CJK characters; an ASCII chars/3.2 estimate would report ~19 tokens.
    assert estimate_tokens([message]) >= 60


def test_plan_summary_replaces_older_turns_and_keeps_the_newest_tail() -> None:
    history = [message for index in range(4) for message in _turn(index)]

    plan = plan_summary(history, target_tokens=estimate_tokens(_turn(3)))

    assert plan.has_older is True
    assert plan.tail == history[-2:]
    assert plan.older == history[:-2]
