"""Korrelation Event -> wartende Workflow-Instanz (Sprint 4).

n8n wartet z. B. im Wait-Node "Auf Wareneingang warten" und hinterlegt dafuer
seine Resume-URL zusammen mit der Retouren-ID. Kommt das passende Event vom
Message Broker (ware.eingegangen, pruefung.abgeschlossen), ruft das Gateway
diese URL auf. Das entspricht der Message Correlation in Camunda ueber den
Business Key (= Retouren-ID).

Kommt ein Event, bevor die Instanz wartet, wird es vorgemerkt und beim
Registrieren sofort zugestellt. Beides liegt in SQLite und uebersteht Neustarts.
"""

import sqlite3
from contextlib import closing
from pathlib import Path

from shopeasy.shared import config
from shopeasy.shared.retourenakte import zeitstempel

SCHEMA = """
CREATE TABLE IF NOT EXISTS korrelationen (
    retouren_id TEXT NOT NULL,
    ereignis    TEXT NOT NULL,
    resume_url  TEXT NOT NULL,
    angelegt_am TEXT NOT NULL,
    PRIMARY KEY (retouren_id, ereignis)
);
CREATE TABLE IF NOT EXISTS vorgemerkt (
    retouren_id TEXT NOT NULL,
    ereignis    TEXT NOT NULL,
    event_json  TEXT NOT NULL,
    angelegt_am TEXT NOT NULL,
    PRIMARY KEY (retouren_id, ereignis)
);
"""


def _verbinden(db_path: str | Path | None = None) -> sqlite3.Connection:
    pfad = Path(db_path or config.WORKFLOW_DB)
    pfad.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(pfad, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def registrieren(
    retouren_id: str, ereignis: str, resume_url: str, db_path: str | Path | None = None
) -> str | None:
    """Hinterlegt die Resume-URL. Gibt ein schon vorgemerktes Event (JSON) zurueck."""
    with closing(_verbinden(db_path)) as conn, conn:
        conn.execute(
            "INSERT OR REPLACE INTO korrelationen VALUES (?, ?, ?, ?)",
            (retouren_id, ereignis, resume_url, zeitstempel()),
        )
        zeile = conn.execute(
            "SELECT event_json FROM vorgemerkt WHERE retouren_id = ? AND ereignis = ?",
            (retouren_id, ereignis),
        ).fetchone()
        if zeile:
            conn.execute(
                "DELETE FROM vorgemerkt WHERE retouren_id = ? AND ereignis = ?",
                (retouren_id, ereignis),
            )
            return zeile["event_json"]
    return None


def resume_url(
    retouren_id: str, ereignis: str, db_path: str | Path | None = None
) -> str | None:
    with closing(_verbinden(db_path)) as conn:
        zeile = conn.execute(
            "SELECT resume_url FROM korrelationen WHERE retouren_id = ? AND ereignis = ?",
            (retouren_id, ereignis),
        ).fetchone()
    return zeile["resume_url"] if zeile else None


def loeschen(retouren_id: str, ereignis: str, db_path: str | Path | None = None) -> None:
    with closing(_verbinden(db_path)) as conn, conn:
        conn.execute(
            "DELETE FROM korrelationen WHERE retouren_id = ? AND ereignis = ?",
            (retouren_id, ereignis),
        )


def vormerken(
    retouren_id: str, ereignis: str, event_json: str, db_path: str | Path | None = None
) -> None:
    with closing(_verbinden(db_path)) as conn, conn:
        conn.execute(
            "INSERT OR REPLACE INTO vorgemerkt VALUES (?, ?, ?, ?)",
            (retouren_id, ereignis, event_json, zeitstempel()),
        )


def alle(db_path: str | Path | None = None) -> list[dict]:
    """Wartende Instanzen (fuer Tasklist und Fehlersuche)."""
    with closing(_verbinden(db_path)) as conn:
        return [
            dict(z)
            for z in conn.execute(
                "SELECT retouren_id, ereignis, angelegt_am FROM korrelationen"
                " ORDER BY angelegt_am"
            )
        ]
