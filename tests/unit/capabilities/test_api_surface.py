"""Contract: get_api_surface exposes live route and request-model metadata."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_api_surface_reports_render_contract_and_paginates(
    app_client: TestClient,
) -> None:
    response = app_client.post(
        "/api/v1/capabilities/get_api_surface",
        json={"path_contains": "/api/v1/chem/validate-smiles"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["success"] is True
    data = body["data"]
    assert data["total"] == 1

    route = data["routes"][0]
    assert route["path"] == "/api/v1/chem/validate-smiles"
    assert route["methods"] == ["POST"]
    assert route["request_model"] == "ValidateSmilesRequest"
    fields = {field["name"]: field for field in route["fields"]}
    assert fields["smiles"]["required"] is False
    assert fields["smiles_list"]["type"] == "list[str] | None"
    assert "list" in fields["smiles_list"]["aliases"]

    first = app_client.post(
        "/api/v1/capabilities/get_api_surface",
        json={"limit": 1},
    ).json()
    second = app_client.post(
        "/api/v1/capabilities/get_api_surface",
        json={"offset": 1, "limit": 1},
    ).json()
    assert first["truncated"] is True
    assert first["next_offset"] == 1
    assert first["data"]["routes"][0]["path"] < second["data"]["routes"][0]["path"]

    image = app_client.post(
        "/api/v1/capabilities/get_api_surface",
        json={"path_contains": "/api/v1/chem/smiles-to-image"},
    ).json()
    image_fields = {
        field["name"]: field for field in image["data"]["routes"][0]["fields"]
    }
    assert image_fields["width"]["default"] == 360
    assert image_fields["width"]["constraints"] == {"ge": 120, "le": 1000}

    constrained = app_client.post(
        "/api/v1/capabilities/get_api_surface",
        json={"path_contains": "/api/v1/pipeline/queue/logs"},
    ).json()
    fields = {
        field["name"]: field for field in constrained["data"]["routes"][0]["fields"]
    }
    assert fields["limit"]["constraints"] == {"ge": 1, "le": 1000}

    queue = app_client.post(
        "/api/v1/capabilities/get_api_surface",
        json={"path_contains": "/api/v1/review/queue"},
    ).json()
    queue_route = queue["data"]["routes"][0]
    assert queue_route["request_model"] is None
    query = {field["name"]: field for field in queue_route["query_params"]}
    assert query["library_root"]["required"] is False
    assert query["item_status"]["aliases"] == ["status"]
    assert query["page_size"]["default"] == 50
    assert query["page_size"]["constraints"] == {"ge": 1, "le": 200}

    item = app_client.post(
        "/api/v1/capabilities/get_api_surface",
        json={"path_contains": "/api/v1/review/items/"},
    ).json()
    item_route = item["data"]["routes"][0]
    assert {field["name"] for field in item_route["path_params"]} == {
        "kind",
        "item_id",
    }
    assert all(field["required"] for field in item_route["path_params"])
