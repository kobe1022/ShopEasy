"""Tests fuer das Mock-Backend (Sprint 4)."""

import pytest
from fastapi.testclient import TestClient

from shopeasy.backend_mock import app as mock


@pytest.fixture
def client():
    mock.stoerungen.update(dict.fromkeys(mock.SERVICES, False))
    mock.erstattungen.clear()
    return TestClient(mock.app)


def test_bestellung_mit_artikeln(client):
    daten = client.get("/orders/ORD-100300", params={"sku": ["SHIRT-WEISS-L"]}).json()
    assert daten["artikel"][0]["sku"] == "SHIRT-WEISS-L"
    assert daten["kunde"]["retourenquote"] < 0.5


def test_erstattung_idempotent(client):
    kopf = {"Idempotency-Key": "RET-2026-000001"}
    erste = client.post("/refunds", json={"retouren_id": "RET-2026-000001", "betrag": 49.9}, headers=kopf).json()
    zweite = client.post("/refunds", json={"retouren_id": "RET-2026-000001", "betrag": 49.9}, headers=kopf).json()
    assert erste["transaktions_id"] == zweite["transaktions_id"]
    assert zweite["doppelt"] is True


def test_stoerung_liefert_503(client):
    client.post("/admin/outage/versand", params={"active": True})
    assert client.post("/labels", json={"retouren_id": "RET-2026-000001"}).status_code == 503


def test_aufgabe_einstellen_und_erledigen(client):
    client.post("/tasks", json={"key": "1-erp", "title": "ERP", "role": "Buchhaltung"})
    client.patch("/tasks/1-erp/complete", json={"result": {"Ergebnis": "Gebucht"}})
    assert client.get("/tasks", params={"status": "ERLEDIGT"}).json()[0]["key"] == "1-erp"
    assert "Aufgabenliste" in client.get("/").text
