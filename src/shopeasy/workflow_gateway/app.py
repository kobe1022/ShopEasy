"""Workflow-Gateway (Sprint 4). Zustaendig: Niklas.

n8n ist die Workflow-Engine, kennt aber weder RabbitMQ-Events im Format von
`shared.events` noch gRPC. Das Gateway verbindet beides:

Broker -> n8n (Consumer auf Warteschlange "workflow"):
- retoure.registriert     -> startet den Retourenprozess (n8n-Webhook)
- ware.eingegangen        -> setzt die wartende Instanz fort (Korrelation)
- pruefung.abgeschlossen  -> setzt die wartende Instanz fort (Korrelation)

n8n -> Akte/Broker (REST):
- POST /workflow/retouren/{id}/status   Status setzen + Status-Event senden
                                        (die sechs Events, die laut docs/events.md
                                        der Workflow sendet)
- GET  /workflow/retouren?bestell_nr=   Dublettenpruefung
- POST /workflow/korrelationen          wartende Instanz anmelden
"""

import json
import threading
import time
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from fastapi import BackgroundTasks, FastAPI, HTTPException, Query
from loguru import logger
from pika.exceptions import AMQPError
from pydantic import BaseModel, ValidationError

from shopeasy.shared import broker, config, retourenakte
from shopeasy.shared.events import (
    EVENT_ZU_STATUS,
    PAYLOAD_MODELS,
    Event,
    EventType,
    build_event,
)
from shopeasy.shared.models import Retoure
from shopeasy.shared.retourenakte import RetoureNichtGefunden
from shopeasy.workflow_gateway import korrelation

QUELLE = "workflow"
QUEUE = "workflow"
ROUTING_KEYS = [
    EventType.RETOURE_REGISTRIERT.value,
    EventType.WARE_EINGEGANGEN.value,
    EventType.PRUEFUNG_ABGESCHLOSSEN.value,
]
KORRELIERBAR = {EventType.WARE_EINGEGANGEN, EventType.PRUEFUNG_ABGESCHLOSSEN}

# Diese Events sendet der Workflow (docs/events.md, Absender "Sprint 4")
WORKFLOW_EVENTS = {
    EventType.RETOURE_ABGELEHNT,
    EventType.LABEL_BEREITGESTELLT,
    EventType.RUECKSENDUNG_UNTERWEGS,
    EventType.RETOURE_ANGENOMMEN,
    EventType.ERSTATTUNG_ABGESCHLOSSEN,
    EventType.RETOURE_STORNIERT,
}

AUFRUF_VERSUCHE = 3
AUFRUF_PAUSE_SEKUNDEN = 2.0


class N8nNichtErreichbar(Exception):
    pass


LOKALE_HOSTS = {"localhost", "127.0.0.1", "::1"}


def n8n_adresse(url: str) -> str:
    """Resume-URL so umschreiben, dass das Gateway n8n erreicht.

    n8n erzeugt Resume-URLs mit seiner eigenen Adresse, meist http://localhost:5678/...
    Im Container zeigt localhost auf den Container selbst. Ist `N8N_URL_INTERN`
    gesetzt, ersetzt das Gateway Schema, Host und Port von lokalen Adressen dadurch.
    Gespeichert wird die URL unveraendert, umgeschrieben wird erst beim Senden.
    """
    if not config.N8N_URL_INTERN:
        return url
    teile = urlsplit(url)
    if teile.hostname not in LOKALE_HOSTS:
        return url
    ziel = urlsplit(config.N8N_URL_INTERN)
    return urlunsplit((ziel.scheme, ziel.netloc, teile.path, teile.query, teile.fragment))


def an_n8n_senden(url: str, daten: dict[str, Any]) -> None:
    """POST an n8n mit Wiederholung (n8n startet evtl. noch oder wartet gleich erst)."""
    url = n8n_adresse(url)
    letzter_fehler: Exception | None = None
    for versuch in range(1, AUFRUF_VERSUCHE + 1):
        try:
            antwort = httpx.post(url, json=daten, timeout=10)
            antwort.raise_for_status()
            return
        except httpx.HTTPError as fehler:
            letzter_fehler = fehler
            logger.warning("n8n-Aufruf {}/{} fehlgeschlagen: {}", versuch, AUFRUF_VERSUCHE, fehler)
            time.sleep(AUFRUF_PAUSE_SEKUNDEN * versuch)
    raise N8nNichtErreichbar(str(letzter_fehler))


# ---------------------------------------------------------------------------
# Broker -> n8n
# ---------------------------------------------------------------------------


def ereignis_verarbeiten(event: Event) -> None:
    """Handler fuer die Warteschlange "workflow". Wirft er, landet die
    Nachricht in der Fehler-Warteschlange retouren.dlq (siehe shared.broker)."""
    if event.event_type == EventType.RETOURE_REGISTRIERT:
        prozess_starten(event)
    elif event.event_type in KORRELIERBAR:
        korrelieren(event)


def prozess_starten(event: Event) -> None:
    """Startereignis des Workflows: Retourenvorgang aus der Akte an n8n uebergeben."""
    retoure = retourenakte.holen(event.retouren_id)
    daten = (
        retoure.model_dump(mode="json")
        if retoure
        else {"retouren_id": event.retouren_id, **event.payload}
    )
    an_n8n_senden(config.N8N_START_WEBHOOK, daten)
    logger.info("Workflow gestartet fuer {}", event.retouren_id)


def korrelieren(event: Event) -> None:
    """Event an die wartende Instanz (Retouren-ID + Event-Typ) zustellen."""
    ereignis = event.event_type.value
    url = korrelation.resume_url(event.retouren_id, ereignis)
    if url is None:
        korrelation.vormerken(event.retouren_id, ereignis, event.model_dump_json())
        logger.info("{} fuer {}: noch keine wartende Instanz, vorgemerkt", ereignis, event.retouren_id)
        return
    an_n8n_senden(url, event.model_dump(mode="json"))
    korrelation.loeschen(event.retouren_id, ereignis)
    logger.info("{} an wartende Instanz von {} zugestellt", ereignis, event.retouren_id)


def _queue_anlegen() -> None:
    with broker.connect(broker.CONSUME_VERSUCHE, broker.CONSUME_PAUSE_SEKUNDEN) as connection:
        channel = connection.channel()
        broker.declare_topology(channel)
        channel.queue_declare(
            QUEUE,
            durable=True,
            arguments={"x-dead-letter-exchange": broker.DEAD_LETTER_EXCHANGE},
        )
        for key in ROUTING_KEYS:
            channel.queue_bind(QUEUE, broker.EXCHANGE, routing_key=key)


def _consumer_schleife() -> None:
    while True:
        try:
            _queue_anlegen()
            broker.consume(QUEUE, ereignis_verarbeiten)
        except Exception:  # noqa: BLE001 - Consumer soll nach Broker-Ausfall weiterlaufen
            logger.exception("Workflow-Consumer abgebrochen, Neustart in 5 s")
            time.sleep(5)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    threading.Thread(target=_consumer_schleife, daemon=True, name="workflow-consumer").start()
    yield


app = FastAPI(title="ShopEasy Workflow-Gateway (Sprint 4)", version="0.1.0", lifespan=lifespan)


# ---------------------------------------------------------------------------
# n8n -> Akte / Broker
# ---------------------------------------------------------------------------


class StatusMeldung(BaseModel):
    event_type: EventType
    payload: dict[str, Any] = {}
    bemerkung: str = ""


class StatusAntwort(BaseModel):
    retoure: Retoure
    event_id: str
    event_gesendet: bool


class KorrelationAnmeldung(BaseModel):
    retouren_id: str
    ereignis: EventType
    resume_url: str


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/workflow/retouren/{retouren_id}/status", response_model=StatusAntwort)
def status_melden(retouren_id: str, meldung: StatusMeldung):
    """Status in der Retourenakte setzen und das passende Status-Event senden.

    422: Event gehoert nicht zum Workflow oder Payload passt nicht (docs/events.md).
    404: Retoure unbekannt. Ist RabbitMQ nicht erreichbar, bleibt der Status
    gesetzt und `event_gesendet` ist false (gleiche Grenze wie Sprint 2).
    """
    if meldung.event_type not in WORKFLOW_EVENTS:
        raise HTTPException(422, f"{meldung.event_type.value} sendet nicht der Workflow")
    try:
        payload = PAYLOAD_MODELS[meldung.event_type].model_validate(meldung.payload)
    except ValidationError as fehler:
        raise HTTPException(422, f"Payload passt nicht: {fehler}") from fehler
    try:
        retoure = retourenakte.status_setzen(
            retouren_id,
            EVENT_ZU_STATUS[meldung.event_type],
            quelle=QUELLE,
            bemerkung=meldung.bemerkung,
        )
    except RetoureNichtGefunden as fehler:
        raise HTTPException(404, str(fehler)) from fehler

    event = build_event(meldung.event_type, retouren_id, QUELLE, payload)
    gesendet = True
    try:
        broker.publish(event)
    except (AMQPError, OSError) as fehler:
        gesendet = False
        logger.warning("Event {} nicht gesendet: {}", event.event_type.value, fehler)
    return StatusAntwort(retoure=retoure, event_id=event.event_id, event_gesendet=gesendet)


@app.get("/workflow/retouren", response_model=list[Retoure])
def retouren_zur_bestellung(bestell_nr: str = Query(min_length=1)):
    """Alle Retouren zu einer Bestellnummer (Dublettenpruefung im Workflow)."""
    return retourenakte.suche_per_bestellung(bestell_nr)


def _vorgemerkt_zustellen(url: str, retouren_id: str, ereignis: str, event_json: str) -> None:
    """Vorgemerktes Event zustellen, sobald die Instanz im Wait-Node steht."""
    time.sleep(1)
    try:
        an_n8n_senden(url, json.loads(event_json))
        korrelation.loeschen(retouren_id, ereignis)
    except N8nNichtErreichbar:
        korrelation.vormerken(retouren_id, ereignis, event_json)
        logger.error("Vorgemerktes {} fuer {} nicht zustellbar", ereignis, retouren_id)


@app.post("/workflow/korrelationen", status_code=201)
def korrelation_anmelden(anmeldung: KorrelationAnmeldung, hintergrund: BackgroundTasks):
    """Wartende Instanz anmelden (Business Key = Retouren-ID)."""
    if anmeldung.ereignis not in KORRELIERBAR:
        raise HTTPException(422, f"Auf {anmeldung.ereignis.value} kann nicht gewartet werden")
    ereignis = anmeldung.ereignis.value
    vorgemerkt = korrelation.registrieren(anmeldung.retouren_id, ereignis, anmeldung.resume_url)
    if vorgemerkt:
        hintergrund.add_task(
            _vorgemerkt_zustellen, anmeldung.resume_url, anmeldung.retouren_id, ereignis, vorgemerkt
        )
    return {"retouren_id": anmeldung.retouren_id, "ereignis": ereignis, "sofort_zugestellt": bool(vorgemerkt)}


@app.get("/workflow/korrelationen")
def korrelationen():
    return korrelation.alle()
