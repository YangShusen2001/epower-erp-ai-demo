FROM frappe/erpnext:v15

USER root

WORKDIR /home/frappe/frappe-bench

COPY apps/epower_erp ./apps/epower_erp
COPY docker/erpnext/create-site.sh /usr/local/bin/epower-create-site.sh

RUN chown -R frappe:frappe ./apps/epower_erp \
    && chmod +x /usr/local/bin/epower-create-site.sh \
    && ./env/bin/pip install --no-cache-dir --no-deps -e ./apps/epower_erp

USER frappe
