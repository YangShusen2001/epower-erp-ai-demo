from __future__ import annotations

import json
import re
from typing import Any, Protocol, runtime_checkable

import httpx
from pydantic import BaseModel, Field

_HTML_TAG_RE = re.compile(r"<[^>]+>")


class ERPAdapterError(Exception):
    """Typed error preserving ERPNext HTTP status and Chinese business error detail."""

    def __init__(self, status_code: int, message: str, *, exc_type: str = "") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.exc_type = exc_type


class MasterDataSnapshot(BaseModel):
    customers: list[str] = Field(default_factory=list)
    items: list[dict[str, str]] = Field(default_factory=list)
    suppliers: list[str] = Field(default_factory=list)


class SOConfirmLineInput(BaseModel):
    item_code: str
    qty: float = Field(gt=0)
    delivery_date: str | None = None
    rate: float | None = Field(default=None, ge=0)
    uom: str | None = None


class SOConfirmInput(BaseModel):
    customer: str
    delivery_date: str
    company: str | None = None
    items: list[SOConfirmLineInput]
    submit: bool = True


class SOCreatedResult(BaseModel):
    sales_order: str
    docstatus: int
    customer: str
    delivery_date: str
    trackers: list[str] = Field(default_factory=list)


class BOMDraftItemInput(BaseModel):
    item_code: str
    qty: float = Field(gt=0)
    uom: str | None = None


class BOMDraftCreatedResult(BaseModel):
    bom_name: str
    tracker: str
    revision_no: int = 1
    review_status: str = "草稿"


class PricingConfirmItemInput(BaseModel):
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    material_request_item: str | None = None
    item_code: str
    supplier: str
    unit_price: float = Field(gt=0)


class PricingUpdatedResult(BaseModel):
    tracker: str
    material_request: str
    current_stage: str
    pricing_status: str
    is_ready: bool
    missing_count: int
    blocking_reason: str = ""


@runtime_checkable
class ERPAdapter(Protocol):
    """Pluggable ERPNext REST API adapter (no shadow ERP state stored in AI sidecar)."""

    def list_trackers(
        self,
        *,
        sales_order: str | None = None,
        current_stage: str | None = None,
        customer: str | None = None,
        auth_header: str | None = None,
    ) -> list[dict[str, Any]]: ...

    def get_tracker_detail(
        self,
        tracker_name: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]: ...

    def get_procurement_detail(
        self,
        tracker_name: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]: ...

    def preview_net_shortage(
        self,
        tracker_name: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]: ...

    def get_pr_pricing_workbench(
        self,
        tracker_name: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]: ...

    def get_bom_version_diff(
        self,
        bom_name: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]: ...

    def get_reminder_status(
        self,
        tracker_name: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]: ...

    def get_master_data(
        self,
        *,
        auth_header: str | None = None,
    ) -> MasterDataSnapshot: ...

    def confirm_draft(
        self, draft_id: str, kind: str, payload: dict[str, Any], *, auth_header: str | None = None
    ) -> dict[str, Any]: ...

    def create_sales_order(
        self,
        payload: SOConfirmInput,
        *,
        auth_header: str | None = None,
    ) -> SOCreatedResult: ...

    def create_bom_draft(
        self,
        tracker_name: str,
        items: list[BOMDraftItemInput],
        *,
        auth_header: str | None = None,
    ) -> BOMDraftCreatedResult: ...

    def record_pr_item_pricing(
        self,
        tracker_name: str,
        items: list[PricingConfirmItemInput],
        *,
        auth_header: str | None = None,
    ) -> PricingUpdatedResult: ...


def extract_frappe_error_message(body: Any, fallback_text: str) -> tuple[str, str]:
    """Decode Frappe's `_server_messages` or `exception` payload into plain Chinese text."""
    if not isinstance(body, dict):
        return (fallback_text or "ERPNext 请求失败", "")

    exc_type = str(body.get("exc_type") or "")
    raw_server_msgs = body.get("_server_messages")
    messages: list[str] = []
    if isinstance(raw_server_msgs, str) and raw_server_msgs.strip():
        try:
            outer = json.loads(raw_server_msgs)
            if isinstance(outer, list):
                for entry in outer:
                    if isinstance(entry, str):
                        try:
                            inner = json.loads(entry)
                            msg = str(inner.get("message") or "")
                        except json.JSONDecodeError:
                            msg = entry
                    elif isinstance(entry, dict):
                        msg = str(entry.get("message") or "")
                    else:
                        msg = str(entry)
                    cleaned = _HTML_TAG_RE.sub("", msg).strip()
                    if cleaned:
                        messages.append(cleaned)
        except json.JSONDecodeError:
            pass

    if messages:
        return ("；".join(messages), exc_type)

    if body.get("message") and isinstance(body["message"], str):
        return (_HTML_TAG_RE.sub("", body["message"]).strip(), exc_type)

    if body.get("exception") and isinstance(body["exception"], str):
        exc_line = body["exception"].splitlines()[-1].strip()
        if ":" in exc_line:
            exc_line = exc_line.split(":", 1)[1].strip()
        if exc_line:
            return (exc_line, exc_type)

    return (fallback_text or "ERPNext 请求失败", exc_type)


def _map_frappe_status(http_status: int, exc_type: str) -> int:
    if http_status in (401, 403) or exc_type == "PermissionError":
        return 403
    if http_status == 404 or exc_type == "DoesNotExistError":
        return 404
    if http_status in (400, 409, 417, 422):
        return 422
    if http_status >= 500:
        return 502
    return 422


class ERPNextAdapter:
    """Real HTTP REST client talking to Frappe / ERPNext and `epower_erp.api.*`."""

    def __init__(
        self,
        *,
        base_url: str,
        site_name: str = "erp.localhost",
        api_key: str = "",
        api_secret: str = "",
        timeout_seconds: float = 15.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.site_name = site_name
        self.api_key = api_key
        self.api_secret = api_secret
        self.timeout_seconds = max(1.0, timeout_seconds)
        self._transport = transport

    def _headers(self, auth_header: str | None) -> dict[str, str]:
        headers: dict[str, str] = {
            "Accept": "application/json",
            "Host": self.site_name,
        }
        effective_auth = (auth_header or "").strip()
        if effective_auth:
            headers["Authorization"] = effective_auth
        elif self.api_key and self.api_secret:
            headers["Authorization"] = f"token {self.api_key}:{self.api_secret}"
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        auth_header: str | None = None,
    ) -> Any:
        url = f"{self.base_url}{path}"
        try:
            with httpx.Client(
                timeout=self.timeout_seconds,
                transport=self._transport,
            ) as client:
                resp = client.request(
                    method,
                    url,
                    headers=self._headers(auth_header),
                    params=params,
                    json=json_body,
                )
        except httpx.TimeoutException as exc:
            raise ERPAdapterError(504, f"连接 ERPNext 超时：{exc}") from exc
        except httpx.HTTPError as exc:
            raise ERPAdapterError(502, f"无法连接 ERPNext 服务：{exc}") from exc

        try:
            payload = resp.json()
        except ValueError:
            payload = None

        if resp.status_code >= 400:
            msg, exc_type = extract_frappe_error_message(payload, resp.text[:300])
            raise ERPAdapterError(
                _map_frappe_status(resp.status_code, exc_type),
                msg,
                exc_type=exc_type,
            )

        if isinstance(payload, dict):
            if "message" in payload:
                return payload["message"]
            if "data" in payload:
                return payload["data"]
        return payload

    def list_trackers(
        self,
        *,
        sales_order: str | None = None,
        current_stage: str | None = None,
        customer: str | None = None,
        auth_header: str | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if sales_order:
            params["sales_order"] = sales_order
        if current_stage:
            params["current_stage"] = current_stage
        if customer:
            params["customer"] = customer
        result = self._request(
            "GET",
            "/api/method/epower_erp.api.tracker.list_so_line_trackers",
            params=params,
            auth_header=auth_header,
        )
        return [dict(item) for item in result] if isinstance(result, list) else []

    def get_tracker_detail(
        self,
        tracker_name: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]:
        result = self._request(
            "GET",
            "/api/method/epower_erp.api.tracker.get_so_line_tracker_detail",
            params={"tracker_name": tracker_name},
            auth_header=auth_header,
        )
        return dict(result) if isinstance(result, dict) else {}

    def get_procurement_detail(
        self,
        tracker_name: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]:
        result = self._request(
            "GET",
            "/api/method/epower_erp.api.procurement.get_procurement_detail",
            params={"tracker_name": tracker_name},
            auth_header=auth_header,
        )
        return dict(result) if isinstance(result, dict) else {}

    def preview_net_shortage(
        self,
        tracker_name: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]:
        result = self._request(
            "GET",
            "/api/method/epower_erp.api.procurement.preview_net_shortage",
            params={"tracker_name": tracker_name},
            auth_header=auth_header,
        )
        return dict(result) if isinstance(result, dict) else {}

    def get_pr_pricing_workbench(
        self,
        tracker_name: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]:
        result = self._request(
            "GET",
            "/api/method/epower_erp.api.procurement.get_pr_pricing_workbench",
            params={"tracker_name": tracker_name},
            auth_header=auth_header,
        )
        return dict(result) if isinstance(result, dict) else {}

    def get_bom_version_diff(
        self,
        bom_name: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]:
        result = self._request(
            "GET",
            "/api/method/epower_erp.api.bom_review.get_bom_version_diff",
            params={"bom_name": bom_name},
            auth_header=auth_header,
        )
        return dict(result) if isinstance(result, dict) else {}

    def get_reminder_status(
        self,
        tracker_name: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]:
        result = self._request(
            "GET",
            "/api/method/epower_erp.api.reminders.get_reminder_status_for_tracker",
            params={"tracker_name": tracker_name},
            auth_header=auth_header,
        )
        return dict(result) if isinstance(result, dict) else {}

    def _get_resource_list(
        self,
        doctype: str,
        *,
        fields: list[str],
        filters: list[list[Any]] | None = None,
        limit: int = 200,
        auth_header: str | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "fields": json.dumps(fields),
            "limit_page_length": limit,
        }
        if filters:
            params["filters"] = json.dumps(filters)
        result = self._request(
            "GET",
            f"/api/resource/{doctype}",
            params=params,
            auth_header=auth_header,
        )
        return [dict(row) for row in result] if isinstance(result, list) else []

    def get_master_data(
        self,
        *,
        auth_header: str | None = None,
    ) -> MasterDataSnapshot:
        customers_rows = self._get_resource_list(
            "Customer",
            fields=["name"],
            filters=[["Customer", "disabled", "=", 0]],
            auth_header=auth_header,
        )
        item_rows = self._get_resource_list(
            "Item",
            fields=["item_code", "item_name", "stock_uom"],
            filters=[["Item", "disabled", "=", 0]],
            auth_header=auth_header,
        )
        supplier_rows = self._get_resource_list(
            "Supplier",
            fields=["name"],
            filters=[["Supplier", "disabled", "=", 0]],
            auth_header=auth_header,
        )
        return MasterDataSnapshot(
            customers=[str(r.get("name") or "") for r in customers_rows if r.get("name")],
            items=[
                {
                    "item_code": str(r.get("item_code") or ""),
                    "item_name": str(r.get("item_name") or r.get("item_code") or ""),
                    "uom": str(r.get("stock_uom") or "Nos"),
                }
                for r in item_rows
                if r.get("item_code")
            ],
            suppliers=[str(r.get("name") or "") for r in supplier_rows if r.get("name")],
        )

    def _resolve_company(self, explicit_company: str | None, *, auth_header: str | None) -> str:
        if explicit_company and explicit_company.strip():
            return explicit_company.strip()
        rows = self._get_resource_list("Company", fields=["name"], limit=1, auth_header=auth_header)
        if not rows:
            raise ERPAdapterError(422, "ERPNext 中尚未配置公司（Company），请先初始化主数据")
        return str(rows[0]["name"])

    def _resolve_warehouse(self, company: str, *, auth_header: str | None) -> str:
        rows = self._get_resource_list(
            "Warehouse",
            fields=["name"],
            filters=[
                ["Warehouse", "company", "=", company],
                ["Warehouse", "is_group", "=", 0],
                ["Warehouse", "disabled", "=", 0],
            ],
            limit=1,
            auth_header=auth_header,
        )
        if not rows:
            raise ERPAdapterError(422, f"公司 {company} 缺少可用明细仓库（Warehouse）")
        return str(rows[0]["name"])

    def _resolve_selling_price_list(self, *, auth_header: str | None) -> str | None:
        rows = self._get_resource_list(
            "Price List",
            fields=["name"],
            filters=[["Price List", "selling", "=", 1], ["Price List", "enabled", "=", 1]],
            limit=1,
            auth_header=auth_header,
        )
        return str(rows[0]["name"]) if rows else None

    def confirm_draft(
        self, draft_id: str, kind: str, payload: dict[str, Any], *, auth_header: str | None = None
    ) -> dict[str, Any]:
        body = dict(payload)
        if kind == "so":
            company = self._resolve_company(payload.get("company"), auth_header=auth_header)
            warehouse = self._resolve_warehouse(company, auth_header=auth_header)
            body["company"] = company
            body["items"] = [dict(line, warehouse=warehouse) for line in payload["items"]]
            body["selling_price_list"] = self._resolve_selling_price_list(auth_header=auth_header)
        result = self._request(
            "POST",
            "/api/method/epower_erp.api.ai_confirmation.confirm_draft",
            json_body={"draft_id": draft_id, "kind": kind, "payload": json.dumps(body)},
            auth_header=auth_header,
        )
        if not isinstance(result, dict):
            raise ERPAdapterError(502, "ERP 未返回确认结果")
        return result

    def create_sales_order(
        self,
        payload: SOConfirmInput,
        *,
        auth_header: str | None = None,
    ) -> SOCreatedResult:
        company = self._resolve_company(payload.company, auth_header=auth_header)
        warehouse = self._resolve_warehouse(company, auth_header=auth_header)
        selling_pl = self._resolve_selling_price_list(auth_header=auth_header)

        so_body: dict[str, Any] = {
            "doctype": "Sales Order",
            "customer": payload.customer,
            "company": company,
            "delivery_date": payload.delivery_date,
            "items": [
                {
                    "item_code": line.item_code,
                    "qty": line.qty,
                    "delivery_date": line.delivery_date or payload.delivery_date,
                    "warehouse": warehouse,
                    **({"rate": line.rate} if line.rate is not None else {}),
                    **({"uom": line.uom} if line.uom else {}),
                }
                for line in payload.items
            ],
        }
        if selling_pl:
            so_body["selling_price_list"] = selling_pl

        created = self._request(
            "POST",
            "/api/resource/Sales Order",
            json_body=so_body,
            auth_header=auth_header,
        )
        if not isinstance(created, dict) or not created.get("name"):
            raise ERPAdapterError(502, "ERPNext 未返回新建销售订单号")

        so_name = str(created["name"])
        docstatus = int(created.get("docstatus") or 0)

        if payload.submit:
            submitted = self._request(
                "PUT",
                f"/api/resource/Sales Order/{so_name}",
                json_body={"docstatus": 1},
                auth_header=auth_header,
            )
            if isinstance(submitted, dict):
                docstatus = int(submitted.get("docstatus") or 1)
            else:
                docstatus = 1

        trackers: list[str] = []
        if docstatus == 1:
            tracker_rows = self.list_trackers(sales_order=so_name, auth_header=auth_header)
            trackers = [str(row["name"]) for row in tracker_rows if row.get("name")]

        return SOCreatedResult(
            sales_order=so_name,
            docstatus=docstatus,
            customer=payload.customer,
            delivery_date=payload.delivery_date,
            trackers=trackers,
        )

    def create_bom_draft(
        self,
        tracker_name: str,
        items: list[BOMDraftItemInput],
        *,
        auth_header: str | None = None,
    ) -> BOMDraftCreatedResult:
        result = self._request(
            "POST",
            "/api/method/epower_erp.api.bom_review.create_bom_draft_for_tracker",
            json_body={
                "tracker_name": tracker_name,
                "items": json.dumps(
                    [
                        {
                            "item_code": item.item_code,
                            "qty": item.qty,
                            **({"uom": item.uom} if item.uom else {}),
                        }
                        for item in items
                    ],
                    ensure_ascii=False,
                ),
            },
            auth_header=auth_header,
        )
        if not isinstance(result, dict) or not result.get("bom_name"):
            raise ERPAdapterError(502, "ERPNext 未返回新建草稿 BOM 单号")
        return BOMDraftCreatedResult(
            bom_name=str(result["bom_name"]),
            tracker=str(result.get("tracker") or tracker_name),
            revision_no=int(result.get("revision_no") or 1),
            review_status=str(result.get("review_status") or "草稿"),
        )

    def record_pr_item_pricing(
        self,
        tracker_name: str,
        items: list[PricingConfirmItemInput],
        *,
        auth_header: str | None = None,
    ) -> PricingUpdatedResult:
        result = self._request(
            "POST",
            "/api/method/epower_erp.api.procurement.record_pr_item_pricing",
            json_body={
                "tracker_name": tracker_name,
                "items": json.dumps(
                    [
                        {
                            **(
                                {"material_request_item": item.material_request_item}
                                if item.material_request_item
                                else {}
                            ),
                            "item_code": item.item_code,
                            "supplier": item.supplier,
                            "unit_price": item.unit_price,
                            "currency": item.currency,
                        }
                        for item in items
                    ],
                    ensure_ascii=False,
                ),
            },
            auth_header=auth_header,
        )
        if not isinstance(result, dict) or not result.get("material_request"):
            raise ERPAdapterError(502, "ERPNext 未返回单价更新结果")
        return PricingUpdatedResult(
            tracker=str(result.get("tracker") or tracker_name),
            material_request=str(result.get("material_request") or ""),
            current_stage=str(result.get("current_stage") or ""),
            pricing_status=str(result.get("pricing_status") or ""),
            is_ready=bool(result.get("is_ready")),
            missing_count=int(result.get("missing_count") or 0),
            blocking_reason=str(result.get("blocking_reason") or ""),
        )
