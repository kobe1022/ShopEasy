#!/usr/bin/env bash
# n8n ohne Docker starten (braucht Node.js 20.19 bis 24). Erster Start laedt n8n herunter.
# Daten (Workflows, wartende Ausfuehrungen) liegen in ~/.n8n und bleiben erhalten.
cd "$(dirname "$0")"
if [ -f sprint4.env ]; then
  set -a; . ./sprint4.env; set +a      # Trello-Listen-IDs fuer den Workflow ($env.TRELLO_LIST_...)
else
  echo "Hinweis: scripts/sprint4.env fehlt (Vorlage: sprint4.env.example) – Trello-Karten gehen dann nicht."
fi
export GENERIC_TIMEZONE=Europe/Berlin
export N8N_DIAGNOSTICS_ENABLED=false
export N8N_PERSONALIZATION_ENABLED=false
export N8N_SECURE_COOKIE=false             # lokal ueber http, sonst sperrt Safari den Login
export N8N_BLOCK_ENV_ACCESS_IN_NODE=false  # Workflow liest die Trello-Listen-IDs aus $env
export NODE_OPTIONS=--max-old-space-size=768
exec npx --yes n8n
