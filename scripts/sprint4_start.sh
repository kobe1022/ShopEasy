#!/usr/bin/env bash
# Sprint 4: alle Dienste OHNE Docker starten (spart viel RAM).
#
# Voraussetzungen (einmalig):
#   brew install rabbitmq && brew services start rabbitmq
#   uv sync --all-groups
# n8n laeuft separat: ./scripts/sprint4_n8n.sh
#
# Aufruf:  ./scripts/sprint4_start.sh            alle Dienste
#          ./scripts/sprint4_start.sh --minimal  ohne Mock-Marktplatz und Consumer (noch weniger RAM)
# Stoppen: ./scripts/sprint4_stop.sh
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p data/logs

if ! nc -z 127.0.0.1 5672 2>/dev/null; then
  echo "RabbitMQ laeuft nicht. Starten mit:  brew services start rabbitmq"
  exit 1
fi

starte() {
  local name=$1; shift
  if [ -f "data/logs/$name.pid" ] && kill -0 "$(cat "data/logs/$name.pid")" 2>/dev/null; then
    echo "  $name laeuft schon"; return
  fi
  nohup uv run --no-sync "$@" > "data/logs/$name.log" 2>&1 &
  echo $! > "data/logs/$name.pid"
  echo "  $name gestartet  (Log: data/logs/$name.log)"
}

echo "Starte Dienste ..."
# uvicorn direkt statt "python -m ...": ohne --reload, also ein Prozess weniger je Dienst
starte return-service   uvicorn shopeasy.return_service.app:app --host 127.0.0.1 --port 8002
starte warehouse-grpc   python -m shopeasy.warehouse_grpc
starte backend-mock     python -m shopeasy.backend_mock
starte workflow-gateway python -m shopeasy.workflow_gateway
if [ "${1:-}" != "--minimal" ]; then
  starte marketplace-mock uvicorn shopeasy.marketplace_mock.app:app --host 127.0.0.1 --port 8001
  starte eventlog         python -m shopeasy.consumers.eventlog
  starte kundeninfo       python -m shopeasy.consumers.kundeninfo
fi

cat <<'T'

Erreichbar:
  Demo-Steuerung          http://127.0.0.1:8003  (Stoerungen, Labels, Erstattungen)
  Aufgaben                Trello-Board
  Retouren-Service        http://127.0.0.1:8002/docs
  Workflow-Gateway        http://127.0.0.1:8004/docs
  Mock-Marktplatz         http://127.0.0.1:8001/docs
  RabbitMQ                http://127.0.0.1:15672  (guest/guest, Plugin: rabbitmq-plugins enable rabbitmq_management)
  n8n                     ./scripts/sprint4_n8n.sh  ->  http://localhost:5678
T
