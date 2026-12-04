"""Attribution precedence: which link a reader should trust.

Covers ``activity_queries.effective_attribution`` — the rule that a human link
outranks the agent's adjudication, which outranks the rules'. A reading may
carry several links at once (a rule baseline plus a human override, or a
contested pair); the read surface must not report them as equals, and a
rejected link must never win.
"""

from __future__ import annotations

from mbforge.service.use_cases.documents.activity_queries import (
    effective_attribution,
)


def _link(method: str, status: str, mol_id: str) -> dict[str, str]:
    return {"method": method, "review_status": status, "mol_id": mol_id}


def test_effective_attribution_precedence() -> None:
    """Human > agent > rule; a rejected or pending link never outranks an
    accepted one, and no usable link returns None."""
    human = _link("human", "accepted", "human-mol")
    agent = _link("agent", "accepted", "agent-mol")
    rule = _link("rule", "accepted", "rule-mol")

    assert effective_attribution([rule, agent, human])["mol_id"] == "human-mol"
    assert effective_attribution([rule, agent])["mol_id"] == "agent-mol"
    assert effective_attribution([human, agent])["mol_id"] == "human-mol"

    rejected_human = _link("human", "rejected", "human-mol")
    assert effective_attribution([rejected_human, agent])["mol_id"] == "agent-mol"

    pending = _link("agent", "pending", "pending-mol")
    assert effective_attribution([pending, agent])["mol_id"] == "agent-mol"

    assert effective_attribution([]) is None
    assert effective_attribution([rejected_human]) is None
