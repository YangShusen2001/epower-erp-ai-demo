#!/usr/bin/env bash
set -euo pipefail

SITE_NAME="${ERPNEXT_SITE_NAME:-erp.localhost}"

echo "==> 1/2 Seeding ERPNext 9 RBAC accounts, master data, and 5 demo SO scenarios on site '${SITE_NAME}'..."
docker compose exec -T backend bench --site "${SITE_NAME}" execute epower_erp.setup.demo_seed.seed_demo_data

echo "==> 2/2 Seeding AI Service engineering knowledge base (RAG)..."
docker compose exec -T ai-service python -m ai_service.seed_knowledge --base-url http://127.0.0.1:8100

echo "==> Demo seed completed cleanly!"
