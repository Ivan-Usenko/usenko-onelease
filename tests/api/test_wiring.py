"""Тести справжнього складання: без жодних підмін залежностей.

Підміна сесії перевіряє маршрути, але лишає неперевіреним саме
складання — налаштування, двигун, сесію на запит і фіксацію транзакції.
"""

from pathlib import Path

from fastapi.testclient import TestClient


def test_real_app_starts_on_empty_database(real_client: TestClient) -> None:
    response = real_client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "listings": 0}


def test_data_survives_between_requests(real_client: TestClient) -> None:
    """Різні запити — різні сесії, але та сама база."""
    created = real_client.post(
        "/listings", json={"title": "Dev", "company": "Acme", "city": "Київ"}
    ).json()
    assert real_client.get(f"/listings/{created['id']}").status_code == 200
    assert real_client.get("/health").json()["listings"] == 1


def test_duplicate_is_409_on_real_database(real_client: TestClient) -> None:
    body = {"title": "Loft", "company": "Acme"}
    assert real_client.post("/listings", json=body).status_code == 201
    assert real_client.post("/listings", json=body).status_code == 409
    assert real_client.get("/health").json()["listings"] == 1


def test_database_file_is_created_from_settings(real_client: TestClient, tmp_path: Path) -> None:
    real_client.get("/health")
    assert (tmp_path / "real.db").exists()
