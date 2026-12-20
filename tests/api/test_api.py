"""Інтеграційні тести API з підміненою сесією (без запуску сервера)."""

from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from onelease.api.deps import get_repository
from onelease.errors import StorageError

# ──────────────────────────────────────────────────────── здоровʼя


def test_health_on_empty_storage(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "listings": 0}


def test_health_counts_listings(filled: TestClient) -> None:
    assert filled.get("/health").json()["listings"] == 6


# ───────────────────────────────────────────────────────── перелік


def test_empty_list(client: TestClient) -> None:
    response = client.get("/listings")
    assert response.status_code == 200
    assert response.json() == {"items": [], "total": 0, "limit": 20, "offset": 0}


def test_list_with_data(filled: TestClient) -> None:
    body = filled.get("/listings").json()
    assert body["total"] == 6
    assert [item["title"] for item in body["items"]] == [
        "flat a",
        "flat b",
        "flat c",
        "flat d",
        "flat e",
        "flat f",
    ]


def test_item_shape(filled: TestClient) -> None:
    item = filled.get("/listings").json()["items"][0]
    assert set(item) == {"id", "title", "company", "price", "city"}
    assert item == {"id": 1, "title": "flat a", "company": "Alpha", "price": 10000, "city": "Київ"}


def test_filter_by_city(filled: TestClient) -> None:
    body = filled.get("/listings", params={"city": "Львів"}).json()
    assert body["total"] == 2
    assert {item["city"] for item in body["items"]} == {"Львів"}


def test_filter_by_min_price(filled: TestClient) -> None:
    body = filled.get("/listings", params={"min_price": 20000}).json()
    assert [item["title"] for item in body["items"]] == ["flat b", "flat d", "flat f"]
    assert body["total"] == 3


def test_filters_together(filled: TestClient) -> None:
    body = filled.get("/listings", params={"city": "Київ", "min_price": 15000}).json()
    assert [item["title"] for item in body["items"]] == ["flat b"]
    assert body["total"] == 1


def test_min_price_skips_unknown_price(filled: TestClient) -> None:
    """Оголошення «за домовленістю» не проходить фільтр за ціною."""
    titles = [i["title"] for i in filled.get("/listings?min_price=0").json()["items"]]
    assert "flat c" not in titles


def test_unknown_city_gives_empty_page(filled: TestClient) -> None:
    response = filled.get("/listings", params={"city": "Атлантида"})
    assert response.status_code == 200
    assert response.json()["items"] == []
    assert response.json()["total"] == 0


def test_limit_cuts_page_but_not_total(filled: TestClient) -> None:
    body = filled.get("/listings", params={"limit": 2}).json()
    assert len(body["items"]) == 2
    assert body["total"] == 6
    assert body["limit"] == 2


def test_offset_shifts_window(filled: TestClient) -> None:
    first = filled.get("/listings", params={"limit": 2}).json()["items"]
    second = filled.get("/listings", params={"limit": 2, "offset": 2}).json()["items"]
    assert [i["title"] for i in second] == ["flat c", "flat d"]
    assert {i["id"] for i in first}.isdisjoint({i["id"] for i in second})


def test_offset_past_the_end(filled: TestClient) -> None:
    body = filled.get("/listings", params={"offset": 100}).json()
    assert body["items"] == []
    assert body["total"] == 6


@pytest.mark.parametrize(
    "query, field",
    [
        ("limit=0", "limit"),
        ("limit=101", "limit"),
        ("limit=abc", "limit"),
        ("offset=-1", "offset"),
        ("min_price=-1", "min_price"),
    ],
)
def test_bad_query_param_is_422(client: TestClient, query: str, field: str) -> None:
    response = client.get(f"/listings?{query}")
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["query", field]


# ─────────────────────────────────────────────────── одне оголошення


def test_get_one(filled: TestClient) -> None:
    response = filled.get("/listings/4")
    assert response.status_code == 200
    assert response.json()["title"] == "flat d"


def test_get_missing_is_404(filled: TestClient) -> None:
    response = filled.get("/listings/999")
    assert response.status_code == 404
    assert "999" in response.json()["detail"]
    assert "Traceback" not in response.text


def test_get_non_numeric_id_is_422(filled: TestClient) -> None:
    response = filled.get("/listings/abc")
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["path", "listing_id"]


# ────────────────────────────────────────────────────────── створення


def test_create_returns_201_with_id(client: TestClient) -> None:
    response = client.post(
        "/listings", json={"title": "studio", "company": "Nova", "price": 15000, "city": "Київ"}
    )
    assert response.status_code == 201
    created = response.json()
    assert created["id"] == 1
    assert client.get(f"/listings/{created['id']}").json() == created


def test_create_normalizes_title(client: TestClient) -> None:
    response = client.post(
        "/listings", json={"title": "  Lead  PENTHOUSE   View ", "company": "  Nova  Group "}
    )
    assert response.status_code == 201
    assert response.json()["title"] == "lead penthouse view"
    assert response.json()["company"] == "Nova Group"


def test_create_defaults(client: TestClient) -> None:
    body = client.post("/listings", json={"title": "room", "company": "Nova"}).json()
    assert body["price"] is None
    assert body["city"] == ""


def test_duplicate_is_409(filled: TestClient) -> None:
    response = filled.post("/listings", json={"title": "flat a", "company": "Alpha"})
    assert response.status_code == 409
    assert "flat a" in response.json()["detail"]
    assert filled.get("/health").json()["listings"] == 6


def test_duplicate_after_normalization_is_409(filled: TestClient) -> None:
    """« FLAT  A » після нормалізації — те саме оголошення, що й «flat a»."""
    response = filled.post("/listings", json={"title": " FLAT  A ", "company": "Alpha"})
    assert response.status_code == 409


@pytest.mark.parametrize(
    "body, field",
    [
        ({"title": "", "company": "Nova"}, "title"),
        ({"title": "   ", "company": "Nova"}, "title"),
        ({"title": "room"}, "company"),
        ({"title": "room", "company": "Nova", "price": 0}, "price"),
        ({"title": "room", "company": "Nova", "price": "дорого"}, "price"),
        ({"title": "room", "company": "Nova", "id": 7}, "id"),
    ],
)
def test_bad_body_is_422(client: TestClient, body: dict[str, Any], field: str) -> None:
    response = client.post("/listings", json=body)
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", field]
    assert client.get("/health").json()["listings"] == 0


# ───────────────────────────────────────────────────────── статистика


def test_top_cities_sorted_by_count(filled: TestClient) -> None:
    response = filled.get("/stats/cities")
    assert response.status_code == 200
    assert response.json() == [
        {"city": "Київ", "count": 3},
        {"city": "Львів", "count": 2},
        {"city": "Одеса", "count": 1},
    ]


def test_top_cities_limit(filled: TestClient) -> None:
    assert filled.get("/stats/cities?limit=1").json() == [{"city": "Київ", "count": 3}]


@pytest.mark.parametrize("limit", [0, 51])
def test_top_cities_limit_bounds(client: TestClient, limit: int) -> None:
    response = client.get(f"/stats/cities?limit={limit}")
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["query", "limit"]


# ─────────────────────────────────────────────────────────── контракт


def test_openapi_lists_all_paths(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()
    assert schema["info"]["title"] == "Onelease API"
    assert set(schema["paths"]) == {
        "/health",
        "/listings",
        "/listings/{listing_id}",
        "/stats/cities",
    }


def test_openapi_documents_create_codes(client: TestClient) -> None:
    post = client.get("/openapi.json").json()["paths"]["/listings"]["post"]
    assert {"201", "409", "422"} <= set(post["responses"])


def test_docs_page_opens(client: TestClient) -> None:
    response = client.get("/docs")
    assert response.status_code == 200
    assert "swagger" in response.text.lower()


# ──────────────────────────────────────────────────── збій сховища


class BrokenRepository:
    """Сховище, кожен виклик якого падає заданим винятком."""

    def __init__(self, error: Exception) -> None:
        self._error = error

    def __getattr__(self, name: str) -> Any:
        def fail(*args: Any, **kwargs: Any) -> Any:
            raise self._error

        return fail


@pytest.mark.parametrize(
    "error",
    [
        StorageError("диск відвалився"),
        OperationalError("SELECT 1", {}, Exception("database is locked")),
    ],
)
def test_storage_failure_is_503(app: FastAPI, error: Exception) -> None:
    app.dependency_overrides[get_repository] = lambda: BrokenRepository(error)
    response = TestClient(app, raise_server_exceptions=False).get("/listings")

    assert response.status_code == 503
    assert response.json() == {"detail": "сховище тимчасово недоступне"}
    # Подробиці лишаються в журналі, клієнт їх не бачить.
    assert "locked" not in response.text
    assert "диск" not in response.text
