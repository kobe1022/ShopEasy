#!/usr/bin/env bash
# Hilfsbefehle fuer die Sprint-4-Testfaelle (Dienste + n8n muessen laufen):
#   webshop ORD-100300 [SKU]        Retoure ueber den Webshop melden (Retouren-Service)
#   marktplatz                      neue Amazon/Zalando-Meldungen abholen (Polling)
#   eingang RET-2026-000001         Wareneingang scannen (gRPC)
#   pruefen RET-2026-000001 ZUSTAND Zustand erfassen (gRPC): NEUWERTIG GETRAGEN BESCHAEDIGT UNVOLLSTAENDIG FALSCHER_ARTIKEL
#   stoerung erp|versand|zahlung an|aus
#   status RET-2026-000001          Status und Historie
set -euo pipefail
cd "$(dirname "$0")/.."
case "${1:-}" in
  webshop)
    curl -s -X POST http://127.0.0.1:8002/returns -H "Content-Type: application/json" -d "{
      \"bestell_nr\": \"${2:-ORD-100300}\", \"kunde_email\": \"max@example.org\",
      \"grund_text\": \"Passt nicht\", \"artikel\": [{\"sku\": \"${3:-PULLI-BLAU-M}\", \"menge\": 1}] }"; echo ;;
  marktplatz)
    curl -s -X POST http://127.0.0.1:8002/returns/poll; echo ;;
  eingang)
    uv run --no-sync python -m shopeasy.clients.scanner_cli receive "$2" ;;
  pruefen)
    extra=(); [ "$3" = "BESCHAEDIGT" ] && extra=(--photo foto-001.jpg)
    uv run --no-sync python -m shopeasy.clients.scanner_cli inspect "$2" "$3" --inspector lager01 ${extra[@]+"${extra[@]}"} ;;
  stoerung)
    aktiv=true; [ "${3:-an}" = "aus" ] && aktiv=false
    curl -s -X POST "http://127.0.0.1:8003/admin/outage/$2?active=$aktiv"; echo ;;
  status)
    curl -s "http://127.0.0.1:8002/returns/$2"; echo ;;
  *) sed -n '2,8p' "$0" ;;
esac
