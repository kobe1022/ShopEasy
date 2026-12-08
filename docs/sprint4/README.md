# Sprint 4 – Workflow mit n8n

Der Soll-Prozess läuft als ausführbarer Workflow in **n8n**. Das ist mit Prof. Heberle als Ersatz für Camunda abgestimmt.
Der Workflow baut auf den Sprint-2-Diensten auf: Retouren-Service, gRPC-Wareneingang und RabbitMQ.

![Architektur](architektur.png)

## Neu in Sprint 4

| Baustein | Port | Code | Aufgabe |
|---|---|---|---|
| n8n-Workflow | 5678 | `n8n/ShopEasy_Retourenprozess.json` | Prozesssteuerung: Gateways, Warten, User Tasks, Fehlerpfade |
| n8n-Fehler-Workflow | – | `n8n/ShopEasy_Fehler_Workflow.json` | unerwartete Fehler → IT-Aufgabe |
| Workflow-Gateway | 8004 | `src/shopeasy/workflow_gateway/` | Brücke n8n ↔ RabbitMQ/Retourenakte |
| Mock-Backend | 8003 | `src/shopeasy/backend_mock/` | ERP/CRM, Versand, Zahlung, Demo-Steuerung (Störungen) |
| Aufgabenliste | – | Trello-Board (n8n-Trello-Node) | eine Karte je menschlicher Aktivität |
| E-Mail-Kanal | 8002 | `POST /returns/email` im Retouren-Service | erfasste Mail-Retoure mit Kanal `EMAIL` anlegen |
| Suche per Bestellung | – | `retourenakte.suche_per_bestellung` | Dublettenprüfung |

**Warum ein Gateway?** n8n kann weder gRPC noch unser Event-Format (`shared/events.py`) direkt. Das Gateway nutzt dieselben Helper wie Sprint 2: `broker.consume` mit Idempotenz und DLQ, `build_event` mit Payload-Prüfung und `retourenakte.status_setzen`.

- **Broker → n8n:** Die Queue `workflow` hört auf `retoure.registriert`, `ware.eingegangen` und `pruefung.abgeschlossen`.
  - `retoure.registriert` startet den Workflow per Webhook. So werden alle Kanäle gleich behandelt.
  - Bei den beiden Lager-Events setzt das Gateway die wartende n8n-Instanz fort. Die Zuordnung läuft über die Retouren-ID als Business Key, wie die Message Correlation in Camunda.
  - Kommt ein Event, bevor die Instanz wartet, merkt das Gateway es vor und stellt es nach.
- **n8n → Akte/Broker:** `POST /workflow/retouren/{id}/status` setzt den Status in der Akte und sendet das Event. Das sind die sechs Events, die laut `docs/events.md` der Workflow sendet.

## Starten (ohne Docker, wenig RAM)

Einmalig:
```shell
brew install rabbitmq && brew services start rabbitmq
uv sync --all-groups
```
Jedes Mal:
```shell
./scripts/sprint4_start.sh          # Python-Dienste im Hintergrund (--minimal = ohne Marktplatz-Mock/Consumer)
./scripts/sprint4_n8n.sh            # n8n im eigenen Terminal (npx, Node 20.19–24)
./scripts/sprint4_stop.sh           # Dienste stoppen
```
Logs liegen in `data/logs/`. Mit Docker geht es auch: `docker compose up -d --build` startet zusätzlich `workflow-gateway` und `backend-mock`. n8n läuft auch dann außerhalb. Das Gateway im Container erreicht n8n über `host.docker.internal`: `N8N_URL_INTERN` (in `docker-compose.yml` gesetzt) schreibt die Resume-URLs `http://localhost:5678/...` dafür um. Ohne die Variable bleiben sie unverändert, so läuft der native Start.

**n8n einrichten (einmalig):**
1. http://localhost:5678 öffnen und den Owner-Account anlegen.
2. Beide JSON-Dateien aus `n8n/` importieren (*Import from File*).
3. **Trello:** Board mit den Listen „Offen“ und „Erledigt“ anlegen. API-Key und Token auf https://trello.com/power-ups/admin erzeugen und in n8n die Credential *Trello API* anlegen. Die Trello-Nodes (alle „Aufgabe: …“ / „Aufgabe erledigt: …“) nutzen sie. Die Listen-IDs kommen nach `scripts/sprint4.env` (Vorlage `sprint4.env.example`), danach n8n neu starten.
4. Den Gmail-Trigger „Retouren-E-Mail eingegangen“ einrichten:
   - Credential *Gmail OAuth2* anlegen: Google-Cloud-Projekt, Gmail API aktivieren, OAuth-Client „Webanwendung“, Redirect `http://localhost:5678/rest/oauth2-credential/callback`.
   - Der Filter steht schon: Betreff enthält Retoure, Rücksendung oder Rückgabe.
5. Im Haupt-Workflow unter *Settings → Error Workflow* den Fehler-Workflow auswählen.
6. Beide Workflows veröffentlichen (*Publish*).

## Menschliche Aktivitäten (Trello + Formular)

1. Der Node „Aufgabe: …“ legt eine Karte in **Offen** an. Titel: `[Rolle] Aufgabe – RET-…`, Beschreibung: Infos und **Formular-Link** (`$execution.resumeFormUrl`).
2. Die Ausführung wartet im Wait-Node, das ist das Formular.
3. Die Mitarbeiterin oder der Mitarbeiter öffnet die Karte, klickt den Link und sendet das Formular ab. Dieses Absenden ist die Bestätigung.
4. Der Node „Aufgabe erledigt: …“ verschiebt die Karte nach **Erledigt** und schreibt das Ergebnis in die Beschreibung.
5. Der Switch wertet das Formularfeld aus.

Warum nicht direkt in Trello entscheiden (Karte verschieben)? Der Trello-Trigger braucht eine öffentlich erreichbare n8n-URL, und eine Karte hat keine Pflichtfelder wie die Begründung. Deshalb steuert n8n Trello nur ausgehend, und die Entscheidung fällt im Formular.

## Ablauf und BPMN-Zuordnung

| Soll-BPMN | Umsetzung |
|---|---|
| Starts Webshop / Marktplatz (REST) | Retouren-Service → `retoure.registriert` → Gateway → Webhook „Retoure registriert (Event)“ |
| Start E-Mail, „Angaben extrahieren (KI)“ (Sprint 4: User Task) | Gmail-Trigger → Formular „Retoureninformation aus Mail erfassen“ → `POST /returns/email` → Start wie oben |
| „Bestell- und Kundendaten abrufen“ | Dubletten über Gateway (Akte), Bestellung über Mock-ERP |
| DMN „Berechtigung und Missbrauchsrisiko“ | Code-Node mit Entscheidungstabelle + Switch |
| User Task „Auffällige Retoure prüfen“ | Trello-Karte + Formular |
| „Retourenlabel erzeugen“ + Status | Mock-Versand → Event `label.bereitgestellt` |
| Subprozess „Rücksendung überwachen“ (30 Tage) | Korrelation `ware.eingegangen` + Wait (max. 30 Tage) → bei Frist User Task „Offene Retoure prüfen“ → ggf. `retoure.storniert` |
| „Wareneingang registrieren“ (gRPC) | Scanner-CLI `receive` → gRPC → Event → Gateway setzt die Instanz fort |
| „Ware prüfen und Zustand erfassen (Scanner-App)“ | Trello-Karte (Hinweis), Scanner-CLI `inspect` → gRPC → `pruefung.abgeschlossen` → Instanz fortsetzen, Karte → Erledigt |
| DMN „Annahme regelbasiert bewerten“ | Code-Node mit Entscheidungstabelle + Switch |
| User Task „Grenzfall entscheiden“ | Formular → `retoure.angenommen` bzw. `retoure.abgelehnt` |
| Parallel: Erstattung ‖ Bestandsbuchung | Mock-Zahlung (Idempotency-Key = Retouren-ID) → `erstattung.abgeschlossen` ‖ User Task ERP-Buchung (Sprint 5: RPA) → Merge (Join) |

## Regeln

**Freigabe** (Hit Policy PRIORITY: abzulehnen > manuelle Prüfung > freigegeben). Nicht berechtigte Retouren werden nie freigegeben. Bei Risiko wird nie automatisch abgelehnt.

| Regel | Bedingung | Ergebnis |
|---|---|---|
| R1 | offene Retoure zur selben Bestellung (Dublette) | abzulehnen |
| R2 | Anmeldung > 30 Tage nach Lieferung | abzulehnen |
| R3 | Artikel von Rückgabe ausgeschlossen | abzulehnen |
| R4 | Artikel nicht in der Bestellung | manuelle Prüfung |
| R5 | Retourenquote > 50 % | manuelle Prüfung |
| R6 | ≥ 3 Retouren in 30 Tagen | manuelle Prüfung |
| R7 | ≥ 2 frühere Ablehnungen | manuelle Prüfung |
| R8 | Warenwert > 500 € | manuelle Prüfung |
| R9 | sonst | freigegeben |

**Annahme** (Hit Policy UNIQUE, Zustand aus gRPC)

| Zustand | Entscheidung | Bestandsart ERP |
|---|---|---|
| NEUWERTIG | annehmen | FREI |
| GETRAGEN | Grenzfall | BWARE |
| UNVOLLSTAENDIG | Grenzfall | BWARE |
| BESCHAEDIGT | Grenzfall (Transport oder Gebrauch? Fotos) | GESPERRT |
| FALSCHER_ARTIKEL | ablehnen | GESPERRT |

## Fehlerbehandlung

- **Kritische Aufrufe** (Retoure anlegen, Dubletten/Bestellung, Label, Erstattung): 3 Versuche, danach Fehlerausgang → Aufgabe „Störung klären“ → *Erneut versuchen* (zurück in denselben Schritt) oder *Abbrechen* (`retoure.storniert`).
- **Idempotenz:** Label und Erstattung laufen über die Retouren-ID, eine Wiederholung führt also nicht zur Doppelzahlung.
- **Status-Events** sind best effort. Ist RabbitMQ weg, bleibt der Status in der Akte gesetzt (`event_gesendet: false`).
- **Gateway → n8n:** 3 Versuche. Ist n8n nicht erreichbar, geht das Event in `retouren.dlq` und nicht verloren.
- **Unerwartete Fehler:** Der Fehler-Workflow legt eine Trello-Karte für die IT mit Link zur Ausführung an.
- **Trello:** Karte anlegen wird 3× versucht. Klappt es nicht, bricht der Workflow ab und landet im Fehler-Workflow. Karte verschieben ist best effort.

## Testfälle

Hilfsskript: `./scripts/sprint4_testfall.sh` · Aufgaben: Trello-Board · Störungen: http://127.0.0.1:8003

| # | Testfall | Ablauf | Erwartung |
|---|---|---|---|
| T1 | Webshop, akzeptiert | `webshop ORD-100300` → `eingang RET-…` → `pruefen RET-… NEUWERTIG` → ERP-Formular | Erstattung automatisch, Status `ERSTATTUNG_ABGESCHLOSSEN`, Ende „abgeschlossen“ |
| T2 | Marktplatz (REST) | `marktplatz` (Polling Amazon/Zalando) | je Meldung eine Instanz; AMZ-RET-001002 → R2 abgelehnt |
| T3 | E-Mail | Mail mit Betreff „Rücksendung ORD-5005“ an das Postfach → Formular (SKU `DAUNENJACKE-L`) | Retoure mit Kanal `EMAIL`, R8 → manuelle Prüfung |
| T4 | manuell → abgelehnt | `webshop ORD-2002` → Formular „Ablehnen“ | `retoure.abgelehnt` |
| T5 | automatisch abgelehnt | `webshop ORD-4004 BIKINI-SCHWARZ-S` | R3, `retoure.abgelehnt` |
| T6 | Dublette | `webshop ORD-100300` erneut, während T1 läuft | R1, `retoure.abgelehnt` |
| T7 | Grenzfall | `webshop ORD-100301` → … → `pruefen RET-… GETRAGEN` → Formular | angenommen bzw. abgelehnt nach Begründung |
| T8 | Versand nicht erreichbar | `stoerung versand an` → `webshop ORD-100302` → `stoerung versand aus` → *Erneut versuchen* | Aufgabe „Störung klären“, danach weiter |
| T9 | Zahlung nicht erreichbar | `stoerung zahlung an` → bis zur Annahme → *Erneut versuchen* | genau eine Erstattung (`GET :8003/refunds`) |
| T10 | ERP nicht erreichbar → Abbruch | `stoerung erp an` → `webshop ORD-100303` → *Vorgang abbrechen* | `retoure.storniert` |

Nachweis: n8n *Executions*, Trello-Liste *Erledigt* (Ergebnis in der Kartenbeschreibung), `status RET-…` (Historie), `data/eventlog.csv`, RabbitMQ-Oberfläche.
Tests ohne Dienste: `uv run pytest tests/test_workflow_gateway.py tests/test_backend_mock.py`.

## Abgrenzung

Folgendes kommt in Sprint 6: Trackingfrist 14 Tage, Event `ruecksendung.unterwegs`, 24-h-Info an die Lagerleitung, Spätzugang/Wiedereröffnung, Gutschein.
Folgendes kommt in Sprint 5: KI-Agent für Mails und RPA-Bot für das ERP. Die User Tasks sind die Andockpunkte dafür.

## KI-Nutzung

| Teil | Wobei die KI geholfen hat |
|---|---|
| Workflow-Gateway, Mock-Backend, `/returns/email`, Tests | Code, Tests |
| n8n-Workflows | Aufbau der Workflows (per Skript erzeugt), Regeltabellen |
| Startskripte, Architekturdiagramm, diese Doku | Entwurf |

<!-- TODO: ergänzen, was ihr selbst geprüft, geändert und entschieden habt (z. B. Schwellenwerte der Regeln) -->
