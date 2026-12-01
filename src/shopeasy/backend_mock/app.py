"""Mock-Backend fuer den Workflow (Sprint 4). Zustaendig: Niklas.

Simuliert die Systeme, die im Repo noch fehlen. Die Aufgaben fuer die
menschlichen Aktivitaeten laufen ueber Trello (n8n-Trello-Node).

  ERP/CRM               GET  /orders/{bestell_nr}?sku=...   Bestell- und Kundendaten
  Versanddienstleister  POST /labels                        Label + Trackingnummer
  Zahlungsdienstleister POST /refunds                       Erstattung (Idempotency-Key)
  Stoerung simulieren   POST /admin/outage/{service}?active=true|false
  Oberflaeche           GET  /                              Demo-Steuerung

Alle Daten liegen nur im Speicher.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from html import escape
from typing import Annotated, Any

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
def bestellung(bestell_nr: str, sku: Annotated[list[str] | None, Query()] = None):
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
# Oberflaeche: Demo-Steuerung (Stoerungen, Labels, Erstattungen)
# ---------------------------------------------------------------------------


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def oberflaeche():
    knoepfe = "".join(
        f"<button class='btn {'aus' if stoerungen[s] else 'an'}' "
        f"onclick=\"fetch('/admin/outage/{s}?active={'false' if stoerungen[s] else 'true'}',"
        f"{{method:'POST'}}).then(()=>location.reload())\">{s.upper()}: "
        f"{'GESTÖRT' if stoerungen[s] else 'OK'}</button> "
        for s in SERVICES
    )
    zeilen_labels = "".join(
        f"<tr><td>{escape(lab['retouren_id'])}</td><td>{escape(lab['tracking_nr'])}</td>"
        f"<td>{escape(lab['erzeugt_am'])}</td></tr>"
        for lab in labels.values()
    ) or "<tr><td colspan=3 class='leer'>noch keine</td></tr>"
    zeilen_erst = "".join(
        f"<tr><td>{escape(e['retouren_id'])}</td><td>{e['betrag']:.2f} €</td>"
        f"<td>{escape(e['transaktions_id'])}</td><td>{escape(e['erstellt_am'])}</td></tr>"
        for e in erstattungen.values()
    ) or "<tr><td colspan=4 class='leer'>noch keine</td></tr>"
    return f"""<!doctype html><html lang="de"><head><meta charset="utf-8"><title>ShopEasy Demo-Steuerung</title>
<meta http-equiv="refresh" content="5"><style>
body{{font-family:system-ui,sans-serif;margin:32px;color:#1f2937;max-width:1000px}}
h2{{margin-top:28px;font-size:18px}} table{{border-collapse:collapse;width:100%}}
td,th{{text-align:left;padding:8px;border-bottom:1px solid #e5e7eb}}
th{{font-size:12px;text-transform:uppercase;color:#6b7280}} .leer{{color:#9ca3af;font-style:italic}}
.btn{{color:#fff;border:0;border-radius:6px;padding:8px 14px;cursor:pointer;font-size:15px}}
.btn.an{{background:#059669}} .btn.aus{{background:#dc2626}}
</style></head><body>
<h1>ShopEasy Mock-Backend – Demo-Steuerung</h1>
<p>Aufgaben der Mitarbeitenden: Trello-Board. Diese Seite aktualisiert sich alle 5 s.</p>
<h2>Service-Störung simulieren</h2><div>{knoepfe}</div>
<h2>Retourenlabels (Versand)</h2>
<table><tr><th>Retoure</th><th>Tracking</th><th>Erzeugt</th></tr>{zeilen_labels}</table>
<h2>Erstattungen (Zahlung)</h2>
<table><tr><th>Retoure</th><th>Betrag</th><th>Transaktion</th><th>Erstellt</th></tr>{zeilen_erst}</table>
</body></html>"""
