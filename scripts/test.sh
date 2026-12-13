#!/usr/bin/env bash
set -euo pipefail

MODE="${1:-unit}"
SITE_NAME="${ERPNEXT_SITE_NAME:-erp.localhost}"

run_unit() {
  echo "==> Running local Python 3.12 unit tests (zero-container)..."
  pytest -v
  echo "==> Running mypy typecheck..."
  mypy apps/epower_erp/epower_erp apps/ai_service/ai_service tests/unit
  echo "==> Running ruff lint..."
  ruff check apps/epower_erp apps/ai_service tests
}

run_container() {
  if ! command -v docker >/dev/null 2>&1; then
    echo "Docker is not installed or not in PATH." >&2
    exit 1
  fi
  echo "==> Ensuring allow_tests is enabled for site '${SITE_NAME}'..."
  docker compose exec -T backend bench --site "${SITE_NAME}" set-config -p allow_tests 1
  echo "==> Running Frappe container bench run-tests for epower_erp on site '${SITE_NAME}'..."
  local test_log
  test_log=$(mktemp)
  trap 'rm -f "${test_log}"' RETURN
  docker compose exec -T backend bench --site "${SITE_NAME}" run-tests --app epower_erp 2>&1 | tee "${test_log}"
  if grep -qE "FAILED \(|ERROR:" "${test_log}" || ! grep -qx "OK" "${test_log}"; then
    exit 1
  fi
}

case "${MODE}" in
  unit)
    run_unit
    ;;
  container)
    run_container
    ;;
  all)
    run_unit
    run_container
    ;;
  *)
    echo "Usage: $0 [unit|container|all]" >&2
    exit 2
    ;;
esac
