"""Retouren-Service (ShopEasy-Seite). Zustaendig: Nikky.

Nimmt Retourenanmeldungen aus allen Kanaelen an und legt sie in der
Retourenakte an (siehe docs/sprint2-plan.md, Abschnitt 3.2):

- Webshop:     POST /returns
- E-Mail:      POST /returns/email (Sprint 4, von der Sachbearbeitung erfasst)
- Marktplatz:  POST /returns/marketplace/{marketplace} (Webhook, Push)
               POST /returns/poll (Abholen mit Quittierung, Pull)
- Abfrage:     GET /returns/{retouren_id} (Status und Historie)

Marktplatz-Formate werden in das einheitliche Modell uebersetzt
(`normalisierung.py`), doppelte Meldungen erkennt die Retourenakte (409).
"""

from typing import Literal

from fastapi import FastAPI, HTTPException
from loguru import logger
from pika.exceptions import AMQPError

from shopeasy.marketplace_mock.formate import AmazonReturn, ZalandoReturn
from shopeasy.return_service import marktplatz_client
from shopeasy.return_service.marktplatz_client import (
    MARKETPLACES,
    MarktplatzNichtErreichbar,
)
from shopeasy.return_service.normalisierung import (
    MeldungNichtUebersetzbar,
    uebersetzen,
)
from shopeasy.return_service.schemas import (
    EmailAnmeldung,
    PollEintrag,
    PollErgebnis,
    RetoureMitHistorie,
    WebshopAnmeldung,
)
from shopeasy.shared import broker, retourenakte
from shopeasy.shared.events import EventType, RetoureRegistriertPayload, build_event
from shopeasy.shared.models import Retoure
from shopeasy.shared.retourenakte import DubletteError

QUELLE = "retouren-service"

app = FastAPI(title="ShopEasy Retouren-Service", version="0.1.0")


def registriert_melden(retoure: Retoure) -> None:
    """Event retoure.registriert an den Message Broker senden (Issue #12).

    Soll-BPMN: Zwischenereignis "Status: Retoure registriert". Kundeninfo und
    Event-Log hoeren auf diese Nachricht (Consumer von Muhammed).

    Ist RabbitMQ nicht erreichbar, bleibt die Retoure trotzdem angelegt; das
    Event wird nur protokolliert. Bekannte Grenze des Prototyps, eine
    Transactional Outbox wuerde das Event spaeter nachsenden.
    """
    payload = RetoureRegistriertPayload(
        **retoure.model_dump(include=set(RetoureRegistriertPayload.model_fields))
    )
    event = build_event(
        EventType.RETOURE_REGISTRIERT, retoure.retouren_id, QUELLE, payload
    )
    try:
        broker.publish(event)
    except (AMQPError, OSError) as fehler:
        logger.warning(
            "Event {} fuer {} nicht gesendet, Broker nicht erreichbar: {}",
            event.event_type.value,
            retoure.retouren_id,
            fehler,
        )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/returns", status_code=201, response_model=Retoure)
def create_return(anmeldung: WebshopAnmeldung):
    """Webshop-Anmeldung entgegennehmen und Retourenvorgang anlegen.

    Soll-BPMN: "Retoure ueber Webshop-Formular anmelden" ->
    "Retourenvorgang anlegen, Retouren-ID vergeben".
    """
    retoure = retourenakte.anlegen(anmeldung.als_neue_retoure(), quelle=QUELLE)
    registriert_melden(retoure)
    return retoure


@app.post("/returns/email", status_code=201, response_model=Retoure)
def create_email_return(anmeldung: EmailAnmeldung):
    """Formlose E-Mail-Retoure anlegen, nachdem die Angaben erfasst wurden (Sprint 4).

    Soll-BPMN: "Retoure formlos per E-Mail anmelden" -> "Retourenvorgang anlegen,
    Retouren-ID vergeben". Das Event retoure.registriert startet danach den
    Workflow, genau wie bei Webshop und Marktplatz.
    """
    retoure = retourenakte.anlegen(anmeldung.als_neue_retoure(), quelle=QUELLE)
    registriert_melden(retoure)
    return retoure


@app.post("/returns/marketplace/{marketplace}", status_code=201, response_model=Retoure)
def receive_marketplace_return(
    marketplace: Literal["amazon", "zalando"], meldung: AmazonReturn | ZalandoReturn
):
    """Marktplatz-Meldung entgegennehmen (Webhook, Push statt Polling).

    Soll-BPMN: Start "Marktplatz-Meldung eingegangen (REST)" ->
    "Retourenvorgang anlegen, Retouren-ID vergeben". Die Meldung wird zuerst in
    das einheitliche Modell uebersetzt (Issue #9).

    Antworten: 201 angelegt, 409 doppelte Meldung (mit bestehender Retouren-ID),
    422 falsches Format oder unbekannter Artikel.
    """
    try:
        neu = uebersetzen(marketplace, meldung)
    except MeldungNichtUebersetzbar as fehler:
        # Soll-BPMN: "Anmeldung pruefen und vervollstaendigen" (manuell)
        raise HTTPException(status_code=422, detail=str(fehler)) from fehler

    try:
        retoure = retourenakte.anlegen(neu, quelle=QUELLE)
    except DubletteError as fehler:
        # Dieselbe Meldung kam schon einmal: keine zweite Retoure anlegen,
        # sondern die bestehende Retouren-ID zurueckmelden (Issue #11).
        raise HTTPException(
            status_code=409,
            detail={
                "meldung": str(fehler),
                "retouren_id": fehler.bestehende_id,
            },
        ) from fehler
    registriert_melden(retoure)
    return retoure


@app.post("/returns/poll", response_model=PollErgebnis)
def poll_marketplaces():
    """Neue Meldungen von Amazon und Zalando abholen (Polling mit Quittierung).

    Je Meldung: uebersetzen, Retoure anlegen, beim Marktplatz quittieren.
    Bereits bekannte Meldungen werden nur quittiert (Dublette). Meldungen, die
    sich nicht uebersetzen lassen, werden nicht quittiert und bleiben offen.
    """
    ergebnis = PollErgebnis()
    for marketplace in MARKETPLACES:
        try:
            meldungen = marktplatz_client.hole_neue_meldungen(marketplace)
        except MarktplatzNichtErreichbar:
            ergebnis.nicht_erreichbar.append(marketplace)
            continue

        for meldung in meldungen:
            externe_id = (
                meldung.returnId if isinstance(meldung, AmazonReturn) else meldung.id
            )
            eintrag = PollEintrag(marketplace=marketplace, externe_id=externe_id)
            try:
                neu = uebersetzen(marketplace, meldung)
                retoure = retourenakte.anlegen(neu, quelle=QUELLE)
            except MeldungNichtUebersetzbar as fehler:
                eintrag.hinweis = str(fehler)
                ergebnis.manuell_pruefen.append(eintrag)
                continue  # nicht quittieren, Meldung bleibt beim Marktplatz offen
            except DubletteError as fehler:
                eintrag.retouren_id = fehler.bestehende_id
                eintrag.hinweis = "bereits angelegt, nur quittiert"
                ergebnis.dubletten.append(eintrag)
            else:
                eintrag.retouren_id = retoure.retouren_id
                ergebnis.angelegt.append(eintrag)
                registriert_melden(retoure)

            try:
                marktplatz_client.quittieren(marketplace, externe_id)
            except MarktplatzNichtErreichbar as fehler:
                # Beim naechsten Abholen kommt die Meldung wieder, wird dann als
                # Dublette erkannt und erneut quittiert: es geht nichts verloren.
                eintrag.hinweis = f"Quittierung fehlgeschlagen: {fehler}"
    return ergebnis


@app.get("/returns/{retouren_id}", response_model=RetoureMitHistorie)
def get_return(retouren_id: str):
    """Status und Historie eines Retourenvorgangs (404, wenn es ihn nicht gibt)."""
    retoure = retourenakte.holen(retouren_id)
    if retoure is None:
        raise HTTPException(
            status_code=404, detail=f"Retoure {retouren_id} nicht gefunden"
        )
    return RetoureMitHistorie(
        **retoure.model_dump(), historie=retourenakte.historie(retouren_id)
    )
