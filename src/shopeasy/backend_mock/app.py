"""Mock-Backend fuer den Workflow (Sprint 4). Zustaendig: Niklas.

Simuliert die Systeme, die im Repo noch fehlen, und bietet eine Aufgabenliste
fuer die menschlichen Aktivitaeten (wie die Camunda-Tasklist):

  ERP/CRM               GET  /orders/{bestell_nr}?sku=...   Bestell- und Kundendaten
  Versanddienstleister  POST /labels                        Label + Trackingnummer
  Zahlungsdienstleister POST /refunds                       Erstattung (Idempotency-Key)
  Aufgabenliste         POST /tasks, PATCH /tasks/{key}/complete, GET /tasks
  Stoerung simulieren   POST /admin/outage/{service}?active=true|false
  Oberflaeche           GET  /                              Tasklist + Demo-Steuerung

Alle Daten liegen nur im Speicher.
"""

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from html import escape
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

app = FastAPI(title="ShopEasy Mock-Backend (Sprint 4)", version="0.1.0")


def jetzt() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# Stoerungen simulieren (Testfall "Ein Service ist nicht erreichbar")
# ---------------------------------------------------------------------------

SERVICES = ["erp", "versand", "zahlung"]
stoerungen: dict[str, bool] = dict.fromkeys(SERVICES, False)


def pruefe_stoerung(service: str) -> None:
    if stoerungen.get(service):
        raise HTTPException(503, f"{service} nicht erreichbar (simulierte Stoerung)")


@app.post("/admin/outage/{service}", summary="Stoerung ein-/ausschalten")
def stoerung_setzen(service: str, active: bool = True):
    if service not in SERVICES:
        raise HTTPException(404, f"Unbekannter Service, erlaubt: {SERVICES}")
    stoerungen[service] = active
    return stoerungen


@app.get("/admin/outage")
def stoerungen_anzeigen():
    return stoerungen


@app.get("/health")
def health():
    return {"status": "ok"}


# ---------------------------------------------------------------------------
# ERP/CRM: Bestell- und Kundendaten
# ---------------------------------------------------------------------------

ARTIKEL: dict[str, dict[str, Any]] = {
    # SKUs aus dem Artikelstamm (return_service/artikelstamm.py)
    "PULLI-BLAU-M": {"name": "Strickpulli blau M", "preis": 49.90},
    "JEANS-SLIM-32": {"name": "Jeans Slim 32", "preis": 79.90},
    "SHIRT-WEISS-L": {"name": "T-Shirt weiss L", "preis": 19.90},
    "KLEID-ROT-S": {"name": "Kleid rot S", "preis": 89.90},
    "SNEAKER-42": {"name": "Sneaker 42", "preis": 119.00},
    "JACKE-SCHWARZ-L": {"name": "Jacke schwarz L", "preis": 149.00},
    # nur fuer Testfaelle
    "BIKINI-SCHWARZ-S": {"name": "Bikini schwarz S", "preis": 39.90, "retournierbar": False},
    "DAUNENJACKE-L": {"name": "Daunenjacke L", "preis": 899.00},
}


def _position(sku: str) -> dict[str, Any]:
    a = ARTIKEL.get(sku, {"name": sku, "preis": 29.90})
    return {"sku": sku, "name": a["name"], "preis": a["preis"], "menge": 1,
            "retournierbar": a.get("retournierbar", True)}


def _bestellung(bestell_nr, tage, skus, quote, retouren_30, ablehnungen):
    artikel = [_position(s) for s in skus]
    return {
        "bestell_nr": bestell_nr,
        "geliefert_am": (date.today() - timedelta(days=tage)).isoformat(),
        "tage_seit_lieferung": tage,
        "artikel": artikel,
        "bestellwert": round(sum(a["preis"] * a["menge"] for a in artikel), 2),
        "kunde": {
            "retourenquote": quote,               # Anteil retournierter Bestellungen
            "retouren_30_tage": retouren_30,      # Haeufung
            "fruehere_ablehnungen": ablehnungen,
        },
    }


# Besondere Testfaelle; jede andere Bestellnummer ist eine unauffaellige Bestellung
TESTBESTELLUNGEN = {
    "ORD-2002": lambda skus: _bestellung("ORD-2002", 10, skus, 0.65, 4, 1),       # Risiko
    "ORD-3003": lambda skus: _bestellung("ORD-3003", 45, skus, 0.10, 0, 0),       # Frist
    "ORD-4004": lambda skus: _bestellung("ORD-4004", 3, ["BIKINI-SCHWARZ-S"], 0.2, 0, 0),
    "ORD-5005": lambda skus: _bestellung("ORD-5005", 7, ["DAUNENJACKE-L"], 0.1, 0, 0),
}


@app.get("/orders/{bestell_nr}", summary="ERP/CRM: Bestell- und Kundendaten")
def bestellung(bestell_nr: str, sku: list[str] = Query(default=[])):
    pruefe_stoerung("erp")
    skus = sku or ["PULLI-BLAU-M"]
    if bestell_nr in TESTBESTELLUNGEN:
        return TESTBESTELLUNGEN[bestell_nr](skus)
    return _bestellung(bestell_nr, 6, skus, 0.15, 0, 0)


# ---------------------------------------------------------------------------
# Versanddienstleister
# ---------------------------------------------------------------------------

class LabelAnfrage(BaseModel):
    retouren_id: str


labels: dict[str, dict] = {}


@app.post("/labels", status_code=201, summary="Versand: Retourenlabel erzeugen")
def label_erzeugen(anfrage: LabelAnfrage):
    pruefe_stoerung("versand")
    if anfrage.retouren_id not in labels:  # idempotent: gleiches Label bei Wiederholung
        labels[anfrage.retouren_id] = {
            "retouren_id": anfrage.retouren_id,
            "versanddienstleister": "DHL",
            "tracking_nr": "DHL" + uuid.uuid4().hex[:10].upper(),
            "erzeugt_am": jetzt(),
        }
    return labels[anfrage.retouren_id]


# ---------------------------------------------------------------------------
# Zahlungsdienstleister (Idempotency-Key = Retouren-ID -> keine Doppelzahlung)
# ---------------------------------------------------------------------------

class ErstattungAnfrage(BaseModel):
    retouren_id: str
    betrag: float


erstattungen: dict[str, dict] = {}


@app.post("/refunds", status_code=201, summary="Zahlung: Erstattung beauftragen")
def erstatten(anfrage: ErstattungAnfrage, idempotency_key: str = Header(alias="Idempotency-Key")):
    pruefe_stoerung("zahlung")
    if idempotency_key in erstattungen:
        return {**erstattungen[idempotency_key], "doppelt": True}
    erstattungen[idempotency_key] = {
        "transaktions_id": "TX-" + uuid.uuid4().hex[:12].upper(),
        "retouren_id": anfrage.retouren_id,
        "betrag": anfrage.betrag,
        "status": "BESTAETIGT",
        "erstellt_am": jetzt(),
        "doppelt": False,
    }
    return erstattungen[idempotency_key]


@app.get("/refunds")
def erstattungen_anzeigen():
    return list(erstattungen.values())


# ---------------------------------------------------------------------------
# Aufgabenliste
# ---------------------------------------------------------------------------

class AufgabeNeu(BaseModel):
    key: str                        # <executionId>-<schritt>
    retouren_id: str | None = None
    title: str
    role: str                       # Kundenservice, Lager, Buchhaltung, IT
    url: str = ""                   # Formular der wartenden n8n-Ausfuehrung (leer = Scanner-App)
    info: str = ""
    context: dict[str, Any] = {}


class AufgabeErledigt(BaseModel):
    result: dict[str, Any] = {}


aufgaben: dict[str, dict] = {}


@app.post("/tasks", status_code=201, summary="Aufgabe einstellen")
def aufgabe_einstellen(a: AufgabeNeu):
    aufgaben[a.key] = {**a.model_dump(), "status": "OFFEN", "erstellt_am": jetzt(),
                       "erledigt_am": None, "result": None}
    return aufgaben[a.key]


@app.patch("/tasks/{key}/complete", summary="Aufgabe abschliessen")
def aufgabe_erledigen(key: str, body: AufgabeErledigt):
    a = aufgaben.get(key)
    if a is None:
        raise HTTPException(404, f"Aufgabe {key} nicht gefunden")
    a.update(status="ERLEDIGT", erledigt_am=jetzt(), result=body.result)
    return a


@app.get("/tasks")
def aufgaben_anzeigen(status: str | None = None):
    return [a for a in aufgaben.values() if status is None or a["status"] == status]


FARBE = {"Kundenservice": "#2563eb", "Lager": "#059669", "Buchhaltung": "#d97706", "IT": "#dc2626"}


def _ergebnis(a: dict) -> str:
    r = {k: v for k, v in (a["result"] or {}).items() if k not in ("submittedAt", "formMode")}
    return escape(json.dumps(r, ensure_ascii=False))[:300]


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def oberflaeche():
    offen = [a for a in sorted(aufgaben.values(), key=lambda x: x["erstellt_am"]) if a["status"] == "OFFEN"]
    erledigt = sorted((a for a in aufgaben.values() if a["status"] == "ERLEDIGT"),
                      key=lambda x: x["erledigt_am"], reverse=True)
    zeilen_offen = "".join(
        f"<tr><td>{escape(a['erstellt_am'][11:19])}</td><td><b>{escape(a['retouren_id'] or '–')}</b></td>"
        f"<td><span class='rolle' style='background:{FARBE.get(a['role'], '#555')}'>{escape(a['role'])}</span></td>"
        f"<td>{escape(a['title'])}<div class='info'>{escape(a['info'])}</div></td><td>"
        + (f"<a class='btn' href='{escape(a['url'])}' target='_blank'>Bearbeiten</a>" if a["url"]
           else "<span class='info'>in der Scanner-App</span>")
        + "</td></tr>"
        for a in offen
    ) or "<tr><td colspan=5 class='leer'>Keine offenen Aufgaben</td></tr>"
    zeilen_erledigt = "".join(
        f"<tr><td>{escape(a['erledigt_am'][11:19])}</td><td>{escape(a['retouren_id'] or '–')}</td>"
        f"<td>{escape(a['role'])}</td><td>{escape(a['title'])}</td><td class='info'>{_ergebnis(a)}</td></tr>"
        for a in erledigt
    ) or "<tr><td colspan=5 class='leer'>Noch nichts erledigt</td></tr>"
    knoepfe = "".join(
        f"<button class='btn {'aus' if stoerungen[s] else 'an'}' "
        f"onclick=\"fetch('/admin/outage/{s}?active={'false' if stoerungen[s] else 'true'}',"
        f"{{method:'POST'}}).then(()=>location.reload())\">{s.upper()}: "
        f"{'GESTÖRT' if stoerungen[s] else 'OK'}</button> "
        for s in SERVICES
    )
    return f"""<!doctype html><html lang="de"><head><meta charset="utf-8"><title>ShopEasy Tasklist</title>
<meta http-equiv="refresh" content="5"><style>
body{{font-family:system-ui,sans-serif;margin:32px;color:#1f2937;max-width:1200px}}
h2{{margin-top:28px;font-size:18px}} table{{border-collapse:collapse;width:100%}}
td,th{{text-align:left;padding:8px;border-bottom:1px solid #e5e7eb;vertical-align:top}}
th{{font-size:12px;text-transform:uppercase;color:#6b7280}} .info{{color:#6b7280;font-size:13px}}
.rolle{{color:#fff;border-radius:4px;padding:2px 8px;font-size:12px}} .leer{{color:#9ca3af;font-style:italic}}
.btn{{background:#111827;color:#fff;border:0;border-radius:6px;padding:6px 12px;text-decoration:none;cursor:pointer}}
.btn.an{{background:#059669}} .btn.aus{{background:#dc2626}}
</style></head><body>
<h1>ShopEasy Retouren – Aufgabenliste</h1>
<div class="info">Menschliche Aktivitäten aus dem n8n-Workflow · aktualisiert alle 5 s</div>
<h2>Offene Aufgaben</h2>
<table><tr><th>Seit</th><th>Retoure</th><th>Rolle</th><th>Aufgabe</th><th></th></tr>{zeilen_offen}</table>
<h2>Demo: Service-Störung simulieren</h2><div>{knoepfe}</div>
<h2>Erledigt</h2>
<table><tr><th>Um</th><th>Retoure</th><th>Rolle</th><th>Aufgabe</th><th>Ergebnis</th></tr>{zeilen_erledigt}</table>
</body></html>"""
