#!/usr/bin/env bash
set -euo pipefail

cd /home/frappe/frappe-bench

SITE_NAME="${ERPNEXT_SITE_NAME:-erp.localhost}"
ADMIN_PASSWORD="${ERPNEXT_ADMIN_PASSWORD:-change-me-admin}"
DB_ROOT_PASSWORD="${DB_ROOT_PASSWORD:-change-me-db-root}"
DEFAULT_LANG="${ERPNEXT_DEFAULT_LANG:-zh}"

export ERPNEXT_DEFAULT_LANG="${DEFAULT_LANG}"

printf 'frappe\nerpnext\nepower_erp\n' > sites/apps.txt

if [ ! -f "sites/${SITE_NAME}/site_config.json" ]; then
  bench new-site "${SITE_NAME}" \
    --mariadb-user-host-login-scope=% \
    --no-mariadb-socket \
    --db-root-password "${DB_ROOT_PASSWORD}" \
    --admin-password "${ADMIN_PASSWORD}" \
    --install-app erpnext \
    --install-app epower_erp \
    --set-default
else
  if ! bench --site "${SITE_NAME}" list-apps | grep -qx "epower_erp"; then
    bench --site "${SITE_NAME}" install-app epower_erp
  fi
  bench --site "${SITE_NAME}" migrate
fi

bench --site "${SITE_NAME}" execute epower_erp.setup.install.ensure_base_setup --kwargs "{'commit': True}"
bench --site "${SITE_NAME}" clear-cache
