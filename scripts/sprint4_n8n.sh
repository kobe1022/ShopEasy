#!/usr/bin/env bash
# n8n ohne Docker starten (braucht Node.js 20.19 bis 24). Erster Start laedt n8n herunter.
# Daten (Workflows, wartende Ausfuehrungen) liegen in ~/.n8n und bleiben erhalten.
export GENERIC_TIMEZONE=Europe/Berlin
export N8N_DIAGNOSTICS_ENABLED=false
export N8N_PERSONALIZATION_ENABLED=false
export NODE_OPTIONS=--max-old-space-size=768   # RAM fuer n8n begrenzen
exec npx --yes n8n
