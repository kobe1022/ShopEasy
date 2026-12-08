"""Tests fuer das Workflow-Gateway (Sprint 4).

Eigene Akte und Korrelations-DB je Test, Broker und n8n werden ersetzt:
gesendete Events und n8n-Aufrufe landen in Listen.
"""

import httpx
import pytest
from fastapi.testclient import TestClient

from shopeasy.shared import broker, config, retourenakte
from shopeasy.shared.events import (
    EventType,
    PruefungAbgeschlossenPayload,
    WareEingegangenPayload,
    build_event,
)
from shopeasy.shared.models import Artikel, Kanal, NeueRetoure, RetourenStatus
from shopeasy.workflow_gateway import app as gateway
from shopeasy.workflow_gateway import korrelation


@pytest.fixture
def umgebung(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "akte.db"))
    monkeypatch.setattr(config, "WORKFLOW_DB", str(tmp_path / "workflow.db"))
    events, aufrufe = [], []
    monkeypatch.setattr(broker, "publish", events.append)
    monkeypatch.setattr(gateway.time, "sleep", lambda _s: None)

    def fake_post(url, json, timeout):
        aufrufe.append((url, json))
        return httpx.Response(200, request=httpx.Request("POST", url))

    monkeypatch.setattr(gateway.httpx, "post", fake_post)
    return events, aufrufe


@pytest.fixture
def client(umgebung):
    return TestClient(gateway.app)  # ohne "with": Consumer-Thread startet nicht


def neue_retoure(bestell_nr="ORD-100300"):
    return retourenakte.anlegen(
        NeueRetoure(
            kanal=Kanal.WEBSHOP,
            bestell_nr=bestell_nr,
            kunde_email="max@example.org",
            grund_text="passt nicht",
            artikel=[Artikel(sku="PULLI-BLAU-M", menge=1)],
        ),
        quelle="test",
    )


def test_status_setzt_akte_und_sendet_event(client, umgebung):
    events, _ = umgebung
    r = neue_retoure()
    antwort = client.post(
        f"/workflow/retouren/{r.retouren_id}/status",
        json={
            "event_type": "label.bereitgestellt",
            "payload": {"tracking_nr": "DHL123", "versanddienstleister": "DHL"},
        },
    )
    assert antwort.status_code == 200
    assert antwort.json()["event_gesendet"] is True
    assert retourenakte.holen(r.retouren_id).status == RetourenStatus.LABEL_BEREITGESTELLT
    assert events[0].event_type == EventType.LABEL_BEREITGESTELLT
    assert events[0].source == "workflow"


def test_status_falscher_payload_422(client, umgebung):
    r = neue_retoure()
    antwort = client.post(
        f"/workflow/retouren/{r.retouren_id}/status",
        json={"event_type": "erstattung.abgeschlossen", "payload": {"betrag": -1, "art": "ZAHLUNG"}},
    )
    assert antwort.status_code == 422


def test_status_nur_workflow_events(client, umgebung):
    r = neue_retoure()
    antwort = client.post(
        f"/workflow/retouren/{r.retouren_id}/status",
        json={"event_type": "ware.eingegangen", "payload": {}},
    )
    assert antwort.status_code == 422


def test_status_unbekannte_retoure_404(client, umgebung):
    antwort = client.post(
        "/workflow/retouren/RET-2026-999999/status",
        json={"event_type": "retoure.storniert", "payload": {"grund": "test"}},
    )
    assert antwort.status_code == 404


def test_retouren_zur_bestellung(client, umgebung):
    neue_retoure("ORD-1")
    neue_retoure("ORD-1")
    neue_retoure("ORD-2")
    antwort = client.get("/workflow/retouren", params={"bestell_nr": "ORD-1"})
    assert [r["bestell_nr"] for r in antwort.json()] == ["ORD-1", "ORD-1"]


def test_registriert_startet_workflow(umgebung):
    _, aufrufe = umgebung
    r = neue_retoure()
    event = build_event(
        EventType.RETOURE_REGISTRIERT,
        r.retouren_id,
        "test",
        gateway.PAYLOAD_MODELS[EventType.RETOURE_REGISTRIERT](
            **r.model_dump(include=set(gateway.PAYLOAD_MODELS[EventType.RETOURE_REGISTRIERT].model_fields))
        ),
    )
    gateway.ereignis_verarbeiten(event)
    url, daten = aufrufe[0]
    assert url == config.N8N_START_WEBHOOK
    assert daten["retouren_id"] == r.retouren_id


def test_wareneingang_setzt_wartende_instanz_fort(client, umgebung):
    _, aufrufe = umgebung
    client.post(
        "/workflow/korrelationen",
        json={"retouren_id": "RET-2026-000001", "ereignis": "ware.eingegangen", "resume_url": "http://n8n/resume/1"},
    )
    event = build_event(
        EventType.WARE_EINGEGANGEN,
        "RET-2026-000001",
        "warehouse-grpc",
        WareEingegangenPayload(scanner_id="S1", pruef_frist="2026-12-01T10:00:00Z"),
    )
    gateway.ereignis_verarbeiten(event)
    assert aufrufe[0][0] == "http://n8n/resume/1"
    assert korrelation.resume_url("RET-2026-000001", "ware.eingegangen") is None


def test_event_vor_korrelation_wird_vorgemerkt(client, umgebung):
    _, aufrufe = umgebung
    event = build_event(
        EventType.PRUEFUNG_ABGESCHLOSSEN,
        "RET-2026-000001",
        "warehouse-grpc",
        PruefungAbgeschlossenPayload(condition="NEUWERTIG", inspector="lager01"),
    )
    gateway.ereignis_verarbeiten(event)
    assert aufrufe == []
    antwort = client.post(
        "/workflow/korrelationen",
        json={"retouren_id": "RET-2026-000001", "ereignis": "pruefung.abgeschlossen", "resume_url": "http://n8n/resume/2"},
    )
    assert antwort.json()["sofort_zugestellt"] is True
    assert aufrufe[0][0] == "http://n8n/resume/2"  # Hintergrundaufgabe laeuft im TestClient direkt


def test_resume_url_im_container_umgeschrieben(client, umgebung, monkeypatch):
    _, aufrufe = umgebung
    monkeypatch.setattr(config, "N8N_URL_INTERN", "http://host.docker.internal:5678")
    client.post(
        "/workflow/korrelationen",
        json={
            "retouren_id": "RET-2026-000001",
            "ereignis": "ware.eingegangen",
            "resume_url": "http://localhost:5678/webhook-waiting/42?a=1",
        },
    )
    event = build_event(
        EventType.WARE_EINGEGANGEN,
        "RET-2026-000001",
        "warehouse-grpc",
        WareEingegangenPayload(scanner_id="S1", pruef_frist="2026-12-01T10:00:00Z"),
    )
    gateway.ereignis_verarbeiten(event)
    assert aufrufe[0][0] == "http://host.docker.internal:5678/webhook-waiting/42?a=1"


@pytest.mark.parametrize(
    ("intern", "url", "erwartet"),
    [
        ("", "http://localhost:5678/x", "http://localhost:5678/x"),
        ("http://host.docker.internal:5678", "http://127.0.0.1:5678/x", "http://host.docker.internal:5678/x"),
        ("http://host.docker.internal:5678", "https://n8n.example.org/x", "https://n8n.example.org/x"),
    ],
)
def test_n8n_adresse(monkeypatch, intern, url, erwartet):
    monkeypatch.setattr(config, "N8N_URL_INTERN", intern)
    assert gateway.n8n_adresse(url) == erwartet


def test_n8n_nicht_erreichbar_wirft(umgebung, monkeypatch):
    def kaputt(url, json, timeout):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(gateway.httpx, "post", kaputt)
    with pytest.raises(gateway.N8nNichtErreichbar):
        gateway.an_n8n_senden("http://n8n/x", {})
