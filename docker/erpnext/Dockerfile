FROM frappe/erpnext:v15

USER root

WORKDIR /home/frappe/frappe-bench

COPY apps/epower_erp ./apps/epower_erp
COPY docker/erpnext/create-site.sh /usr/local/bin/epower-create-site.sh

RUN chmod +x /usr/local/bin/epower-create-site.sh \
    && ./env/bin/pip install --no-cache-dir --no-deps --no-build-isolation -e ./apps/epower_erp \
    && chown -R frappe:root ./apps/epower_erp

USER frappe
