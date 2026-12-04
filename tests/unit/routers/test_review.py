from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from mbforge.db.sqlite.database import DatabaseManager
from mbforge.service.ports import get_repositories


def _edit_headers(app_client: TestClient, tmp_library: Path) -> dict[str, str]:
    app_client.get("/api/v1/capabilities/guide")
    token = (
        (tmp_library / ".mbforge" / "capability-token")
        .read_text(encoding="utf-8")
        .strip()
    )
    return {"x-mbforge-token": token}


def test_an_ai_proposal_enters_the_queue_and_freezes_after_a_decision(
    app_client: TestClient, tmp_library: Path
) -> None:
    """The assistant may propose, revise and then lose the target to a human."""
    from mbforge.db.source_evidence import persist_source_evidence
    from mbforge.domain.evidence import SourceEvidence

    root = str(tmp_library)
    evidence = SourceEvidence.create(
        doc_id="doc-1",
        page=1,
        bbox=(10.0, 10.0, 200.0, 30.0),
        raw_text="ICs0 = 64.6 nM",
    )
    persist_source_evidence(tmp_library, [evidence])
    body = {
        "items": [
            {
                "doc_id": "doc-1",
                "target_kind": "evidence",
                "target_id": evidence.evidence_id,
                "field": "raw_text",
                "before": "ICs0 = 64.6 nM",
                "after": "IC50 = 64.6 nM",
                "rationale": "glyph damage: ICs0 is the OCR reading of IC50",
                "evidence_ids": [evidence.evidence_id],
            }
        ],
    }
    headers = _edit_headers(app_client, tmp_library)

    created = app_client.post(
        "/api/v1/capabilities/propose_review", json=body, headers=headers
    )
    assert created.status_code == 200
    item = created.json()["data"]["items"][0]
    assert item["action"] == "created" and item["status"] == "pending"

    queue = app_client.get(
        "/api/v1/review/queue",
        params={"library_root": root, "kind": "ai_review"},
    )
    assert queue.status_code == 200 and queue.json()["total"] == 1
    assert queue.json()["items"][0]["payload"]["proposal"]["after"] == "IC50 = 64.6 nM"

    decision = app_client.post(
        "/api/v1/capabilities/decide_review",
        json={
            "items": [{"kind": "ai_review", "item_id": item["item_id"]}],
            "action": "confirm",
            "reason": "the reading should be IC50",
        },
        headers=headers,
    )
    assert decision.status_code == 200 and decision.json()["data"]["updated"] == 1

    again = app_client.post(
        "/api/v1/capabilities/propose_review", json=body, headers=headers
    )
    assert again.status_code == 200
    assert again.json()["data"]["items"][0]["action"] == "refused"
    assert "human already decided" in again.json()["data"]["items"][0]["error"]


def test_a_filtered_batch_confirms_every_text_proposal_of_one_document(
    app_client: TestClient, tmp_library: Path
) -> None:
    """One click approves the whole patent (or all text) without a selection list."""
    from mbforge.db.source_evidence import persist_source_evidence
    from mbforge.domain.evidence import SourceEvidence

    root = str(tmp_library)
    evidence = [
        SourceEvidence.create(
            doc_id="doc-1",
            page=1,
            bbox=(10.0, 10.0 + index * 40.0, 200.0, 30.0 + index * 40.0),
            raw_text=f"reading {index}",
        )
        for index in range(2)
    ]
    persist_source_evidence(tmp_library, evidence)
    proposals = [
        {
            "doc_id": "doc-1",
            "target_kind": "evidence",
            "target_id": item.evidence_id,
            "field": "raw_text",
            "after": f"corrected {index}",
        }
        for index, item in enumerate(evidence)
    ]
    created = app_client.post(
        "/api/v1/capabilities/propose_review",
        json={"items": proposals},
        headers=_edit_headers(app_client, tmp_library),
    )
    assert created.status_code == 200
    assert [entry["action"] for entry in created.json()["data"]["items"]] == [
        "created",
        "created",
    ]

    batch = app_client.post(
        "/api/v1/capabilities/decide_review",
        json={
            "scope": {
                "kind": "ai_review",
                "doc_id": "doc-1",
                "target_kind": "evidence",
            },
            "action": "confirm",
            "reason": "approved all text",
        },
        headers=_edit_headers(app_client, tmp_library),
    )
    assert batch.status_code == 200
    assert batch.json()["data"]["updated"] == 2

    pending = app_client.get(
        "/api/v1/review/queue",
        params={"library_root": root, "kind": "ai_review", "status": "pending"},
    )
    assert pending.json()["total"] == 0


def test_review_center_decides_one_item_and_refuses_unusable_input(
    app_client: TestClient, tmp_library
) -> None:
    """The review center's own write path: one click records the human decision."""
    root = str(tmp_library)
    DatabaseManager.get(root).initialize()
    repo = get_repositories(root).review
    repo.insert_review_item(
        item_id="ui-1",
        kind="missing_evidence",
        doc_id="doc-1",
        reasons=["missing_crop"],
    )

    decided = app_client.post(
        "/api/v1/review/decide",
        params={"library_root": root},
        json={
            "kind": "missing_evidence",
            "item_id": "ui-1",
            "action": "confirm",
            "reason": "crop exists on the page",
        },
    )
    assert decided.status_code == 200
    assert decided.json()["updated"] == 1
    assert decided.json()["skipped"] == 0
    assert decided.json()["results"][0]["status"] == "confirmed"

    history = app_client.get(
        "/api/v1/review/history",
        params={"library_root": root, "entity_id": "ui-1"},
    )
    assert history.json()["history"][0]["action"] == "confirm"
    assert history.json()["history"][0]["reason"] == "crop exists on the page"

    missing = app_client.post(
        "/api/v1/review/decide",
        params={"library_root": root},
        json={"kind": "missing_evidence", "item_id": "absent", "action": "reject"},
    )
    assert missing.status_code == 200
    assert missing.json()["updated"] == 0
    assert missing.json()["skipped"] == 1
    assert missing.json()["results"][0]["error"]

    unknown = app_client.post(
        "/api/v1/review/decide",
        params={"library_root": root},
        json={"kind": "not_a_kind", "item_id": "ui-1", "action": "confirm"},
    )
    assert unknown.status_code == 422


def test_review_queue_stats_and_batch_decision(
    app_client: TestClient, tmp_library
) -> None:
    root = str(tmp_library)
    db = DatabaseManager.get(root)
    db.initialize()
    repo = get_repositories(root).review
    repo.insert_review_item(
        item_id="native-1",
        kind="missing_evidence",
        doc_id="doc-1",
        reasons=["missing_crop"],
    )

    queue = app_client.get(
        "/api/v1/review/queue",
        params={"library_root": root, "status": "pending"},
    )
    assert queue.status_code == 200
    assert queue.json()["total"] == 1
    assert queue.json()["items"][0]["kind"] == "missing_evidence"

    decision = app_client.post(
        "/api/v1/capabilities/decide_review",
        json={
            "items": [
                {"kind": "missing_evidence", "item_id": "native-1"},
                {"kind": "missing_evidence", "item_id": "missing"},
            ],
            "action": "reject",
            "reason": "confirmed not actionable",
        },
        headers=_edit_headers(app_client, tmp_library),
    )
    assert decision.status_code == 200
    assert decision.json()["data"]["updated"] == 1
    assert decision.json()["data"]["skipped"] == 1

    stats = app_client.get("/api/v1/review/stats", params={"library_root": root})
    assert stats.status_code == 200
    assert stats.json()["pending"] == 0
    assert {row["status"] for row in stats.json()["items"]} == {"rejected"}

    history = app_client.get(
        "/api/v1/review/history",
        params={"library_root": root, "entity_id": "native-1"},
    )
    assert history.status_code == 200
    assert history.json()["history"][0]["action"] == "reject"
