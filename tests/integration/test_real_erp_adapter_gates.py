from __future__ import annotations

import os
from datetime import date, timedelta

import httpx
import pytest
from ai_service.interfaces.erp import (
    BOMDraftItemInput,
    ERPAdapterError,
    ERPNextAdapter,
    PricingConfirmItemInput,
    SOConfirmInput,
    SOConfirmLineInput,
)

LIVE_ENABLED = os.environ.get("ERPNEXT_LIVE_TEST", "") == "1"

pytestmark = pytest.mark.skipif(
    not LIVE_ENABLED,
    reason="Set ERPNEXT_LIVE_TEST=1 with live ERPNext container to run ERPAdapter gate checks.",
)


def _live_adapter() -> ERPNextAdapter:
    return ERPNextAdapter(
        base_url=os.environ.get("ERPNEXT_BASE_URL", "http://127.0.0.1:8080"),
        site_name=os.environ.get("ERPNEXT_SITE_NAME", "erp.localhost"),
        api_key=os.environ["ERPNEXT_API_KEY"],
        api_secret=os.environ["ERPNEXT_API_SECRET"],
        timeout_seconds=20.0,
    )


def test_real_erp_adapter_honors_backend_gates() -> None:
    adapter = _live_adapter()
    master = adapter.get_master_data()
    assert master.items, "Live ERPNext site must contain at least one Item"
    assert master.customers, "Live ERPNext site must contain at least one Customer"

    fg_item = os.environ.get("ERPNEXT_TEST_FG_ITEM", master.items[0]["item_code"])
    rm_item = os.environ.get(
        "ERPNEXT_TEST_RM_ITEM",
        master.items[1]["item_code"] if len(master.items) > 1 else fg_item,
    )
    customer = os.environ.get("ERPNEXT_TEST_CUSTOMER", master.customers[0])
    delivery = (date.today() + timedelta(days=14)).isoformat()

    created_so = adapter.create_sales_order(
        SOConfirmInput(
            customer=customer,
            delivery_date=delivery,
            items=[SOConfirmLineInput(item_code=fg_item, qty=10, rate=100)],
            submit=True,
        )
    )
    assert created_so.docstatus == 1
    assert len(created_so.trackers) == 1
    tracker_name = created_so.trackers[0]

    created_bom_name = ""
    try:
        # Unauthorized role check if ERPNEXT_SALES_AUTH_HEADER is provided
        sales_auth = os.environ.get("ERPNEXT_SALES_AUTH_HEADER", "").strip()
        if sales_auth:
            with pytest.raises(ERPAdapterError) as auth_exc:
                adapter.create_bom_draft(
                    tracker_name,
                    [BOMDraftItemInput(item_code=rm_item, qty=2.0)],
                    auth_header=sales_auth,
                )
            assert auth_exc.value.status_code == 403

        # Authorized draft BOM creation succeeds
        bom_res = adapter.create_bom_draft(
            tracker_name,
            [BOMDraftItemInput(item_code=rm_item, qty=2.0)],
        )
        created_bom_name = bom_res.bom_name
        assert bom_res.review_status == "草稿"

        # ERPNext backend hard gate must block approving BOM before 符方/样板/物料放行
        headers = {
            "Host": adapter.site_name,
            "Authorization": f"token {adapter.api_key}:{adapter.api_secret}",
            "Accept": "application/json",
        }
        with httpx.Client(timeout=15.0) as client:
            approve_resp = client.post(
                f"{adapter.base_url}/api/method/epower_erp.api.bom_review.approve_bom",
                headers=headers,
                json={"bom_name": created_bom_name},
            )
        assert approve_resp.status_code >= 400

        # ERPNext backend gate must block PR pricing write before PR exists
        with pytest.raises(ERPAdapterError) as price_exc:
            adapter.record_pr_item_pricing(
                tracker_name,
                [
                    PricingConfirmItemInput(
                        item_code=rm_item,
                        supplier="__NONEXISTENT_SUPPLIER__",
                        unit_price=10.0,
                        currency="CNY",
                    )
                ],
            )
        assert price_exc.value.status_code in (403, 404, 422)
    finally:
        # Best-effort cleanup of test records
        headers = {
            "Host": adapter.site_name,
            "Authorization": f"token {adapter.api_key}:{adapter.api_secret}",
            "Accept": "application/json",
        }
        with httpx.Client(timeout=15.0) as client:
            if created_bom_name:
                client.delete(
                    f"{adapter.base_url}/api/resource/BOM/{created_bom_name}",
                    headers=headers,
                )
            client.put(
                f"{adapter.base_url}/api/resource/Sales Order/{created_so.sales_order}",
                headers=headers,
                json={"docstatus": 2},
            )
