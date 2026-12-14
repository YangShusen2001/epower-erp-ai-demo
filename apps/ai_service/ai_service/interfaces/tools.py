from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel

from ai_service.interfaces.erp import ERPAdapter

_SENSITIVE_PRICE_KEYS: frozenset[str] = frozenset(
    {
        "rate",
        "base_rate",
        "price_list_rate",
        "base_price_list_rate",
        "net_rate",
        "base_net_rate",
        "amount",
        "base_amount",
        "net_amount",
        "base_net_amount",
        "total",
        "base_total",
        "net_total",
        "base_net_total",
        "grand_total",
        "base_grand_total",
        "rounded_total",
        "base_rounded_total",
        "confirmed_rate",
        "unit_price",
        "purchase_rate",
        "purchase_unit_price",
        "historical_prices",
        "historical_price",
        "latest_historical_price",
        "last_purchase_rate",
        "reference_price",
        "po_amount",
        "po_total",
        "item_price",
        "epower_confirmed_rate",
        "epower_item_price",
        "target",
        "smtp_emails",
        "wecom_webhook",
    }
)


def strip_sensitive_tool_fields(value: Any) -> Any:
    """Recursively remove purchasing prices, PO amounts, emails, and webhooks from tool outputs."""
    if isinstance(value, dict):
        return {
            str(k): strip_sensitive_tool_fields(v)
            for k, v in value.items()
            if str(k) not in _SENSITIVE_PRICE_KEYS
        }
    if isinstance(value, list):
        return [strip_sensitive_tool_fields(item) for item in value]
    return value


class ToolExecutionError(Exception):
    """Raised when a tool invocation violates read-only or call-budget rules."""


class ToolCallTrace(BaseModel):
    tool_name: str
    arguments_summary: str
    ok: bool
    latency_ms: int
    round_index: int = 1
    error: str | None = None


@dataclass(frozen=True, slots=True)
class ReadOnlyTool:
    """Strict read-only tool definition registered for AI multi-tool invocation."""

    name: str
    description: str
    parameters_schema: dict[str, Any]
    handler: Callable[[dict[str, Any], str | None], Any]
    read_only: bool = True


@runtime_checkable
class TrackingToolContext(Protocol):
    """Session-scoped anonymization & lookup bridge for the 6 read-only tracking tools."""

    def tool_get_active_tracking_queue(
        self,
        *,
        stage: str | None = None,
        only_blocked: bool = False,
        urgency_days_max: int | None = None,
        include_completed: bool = False,
    ) -> dict[str, Any]: ...

    def tool_get_so_line_detail(
        self,
        ref_id: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]: ...

    def tool_get_workflow_return_history(
        self,
        ref_id: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]: ...

    def tool_get_bom_version_diff(
        self,
        ref_id: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]: ...

    def tool_get_net_shortage_and_pricing_status(
        self,
        ref_id: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]: ...

    def tool_get_reminder_records(
        self,
        ref_id: str,
        *,
        auth_header: str | None = None,
    ) -> dict[str, Any]: ...


def _summarize_args(arguments: dict[str, Any]) -> str:
    if not arguments:
        return "{}"
    keys = sorted(arguments.keys())
    return json.dumps({k: arguments[k] for k in keys[:5]}, ensure_ascii=False)[:180]


class ToolRegistry:
    """Registry enforcing strictly read-only tools and per-turn tool execution caps."""

    def __init__(self, *, max_tool_calls: int = 8) -> None:
        self._tools: dict[str, ReadOnlyTool] = {}
        self.max_tool_calls = max(1, max_tool_calls)

    def register(self, tool: ReadOnlyTool) -> None:
        if not tool.read_only:
            raise ValueError(f"工具 {tool.name} 必须为只读（read_only=True）")
        if tool.name in self._tools:
            raise ValueError(f"工具 {tool.name} 已注册，禁止重复注册")
        self._tools[tool.name] = tool

    def list_names(self) -> list[str]:
        return list(self._tools.keys())

    def describe_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": tool.name,
                "description": tool.description,
                "read_only": tool.read_only,
            }
            for tool in self._tools.values()
        ]

    def get_openai_tool_schemas(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.parameters_schema,
                },
            }
            for tool in self._tools.values()
        ]

    def execute(
        self,
        name: str,
        arguments: dict[str, Any] | str,
        *,
        call_count: int = 0,
        round_index: int = 1,
        auth_header: str | None = None,
    ) -> tuple[Any, ToolCallTrace]:
        if call_count >= self.max_tool_calls:
            raise ToolExecutionError(f"超出单次请求最大工具调用次数限制（{self.max_tool_calls}）")

        tool = self._tools.get(name)
        if tool is None:
            raise ToolExecutionError(f"未注册的只读工具：{name}")
        if not tool.read_only:
            raise ToolExecutionError(f"拒绝执行非只读工具：{name}")

        if isinstance(arguments, str):
            try:
                parsed = json.loads(arguments) if arguments.strip() else {}
            except json.JSONDecodeError as exc:
                raise ToolExecutionError(f"工具 {name} 参数 JSON 非法：{exc}") from exc
            args_dict = dict(parsed) if isinstance(parsed, dict) else {}
        else:
            args_dict = dict(arguments)

        start = time.perf_counter()
        try:
            result = tool.handler(args_dict, auth_header)
            trace = ToolCallTrace(
                tool_name=name,
                arguments_summary=_summarize_args(args_dict),
                ok=True,
                latency_ms=int((time.perf_counter() - start) * 1000),
                round_index=max(1, round_index),
            )
            return result, trace
        except Exception as exc:
            trace = ToolCallTrace(
                tool_name=name,
                arguments_summary=_summarize_args(args_dict),
                ok=False,
                latency_ms=int((time.perf_counter() - start) * 1000),
                round_index=max(1, round_index),
                error=str(exc),
            )
            return {"error": str(exc)}, trace


def _standalone_queue(erp_adapter: ERPAdapter, args: dict[str, Any], auth: str | None) -> Any:
    rows = erp_adapter.list_trackers(
        sales_order=args.get("sales_order"),
        current_stage=args.get("stage") or args.get("current_stage"),
        auth_header=auth,
    )
    only_blocked = bool(args.get("only_blocked"))
    include_completed = bool(args.get("include_completed", False))
    filtered: list[dict[str, Any]] = []
    for row in rows:
        stage = str(row.get("current_stage") or "")
        if not include_completed and stage in ("采购完成", "齐料完成", "已取消"):
            continue
        if only_blocked and not str(row.get("blocking_reason") or "").strip():
            continue
        filtered.append(row)
    return strip_sensitive_tool_fields({"count": len(filtered), "items": filtered})


def _standalone_detail(erp_adapter: ERPAdapter, args: dict[str, Any], auth: str | None) -> Any:
    target = str(args.get("ref_id") or args.get("tracker_name") or "").strip()
    return strip_sensitive_tool_fields(erp_adapter.get_tracker_detail(target, auth_header=auth))


def _standalone_history(erp_adapter: ERPAdapter, args: dict[str, Any], auth: str | None) -> Any:
    target = str(args.get("ref_id") or args.get("tracker_name") or "").strip()
    detail = erp_adapter.get_tracker_detail(target, auth_header=auth)
    return strip_sensitive_tool_fields(
        {
            "tracker": target,
            "current_stage": detail.get("current_stage", ""),
            "history": detail.get("history", []),
            "bom_review_logs": detail.get("bom_review_logs", []),
        }
    )


def _standalone_bom_diff(erp_adapter: ERPAdapter, args: dict[str, Any], auth: str | None) -> Any:
    bom_name = str(args.get("bom_name") or "").strip()
    if not bom_name:
        target = str(args.get("ref_id") or args.get("tracker_name") or "").strip()
        if target:
            detail = erp_adapter.get_tracker_detail(target, auth_header=auth)
            bom_name = str(
                detail.get("active_bom") or (detail.get("linked_documents") or {}).get("bom") or ""
            )
    if not bom_name:
        return {"has_bom": False, "message": "当前订单行尚未关联物料清单（BOM）"}
    return strip_sensitive_tool_fields(erp_adapter.get_bom_version_diff(bom_name, auth_header=auth))


def _standalone_shortage_pricing(
    erp_adapter: ERPAdapter, args: dict[str, Any], auth: str | None
) -> Any:
    target = str(args.get("ref_id") or args.get("tracker_name") or "").strip()
    proc = erp_adapter.get_procurement_detail(target, auth_header=auth)
    shortage: dict[str, Any] = {}
    if proc.get("active_bom") or proc.get("material_request"):
        try:
            shortage = erp_adapter.preview_net_shortage(target, auth_header=auth)
        except Exception:
            shortage = {}
    return strip_sensitive_tool_fields({"procurement": proc, "net_shortage": shortage})


def _standalone_reminders(erp_adapter: ERPAdapter, args: dict[str, Any], auth: str | None) -> Any:
    target = str(args.get("ref_id") or args.get("tracker_name") or "").strip()
    return strip_sensitive_tool_fields(erp_adapter.get_reminder_status(target, auth_header=auth))


def build_default_tool_registry(
    erp_adapter: ERPAdapter,
    *,
    max_tool_calls: int = 8,
    session_context: TrackingToolContext | None = None,
) -> ToolRegistry:
    """Register the 6 strictly read-only ERPNext tracking & diagnosis tools."""
    registry = ToolRegistry(max_tool_calls=max_tool_calls)
    id_param = "ref_id" if session_context is not None else "tracker_name"

    registry.register(
        ReadOnlyTool(
            name="get_active_tracking_queue",
            description=(
                "只读查询活跃销售订单行（SO Line）追踪队列，支持按阶段、仅看阻塞项或临期天数过滤。"
            ),
            parameters_schema={
                "type": "object",
                "properties": {
                    "stage": {"type": "string", "description": "可选：按当前阶段标签过滤"},
                    "only_blocked": {
                        "type": "boolean",
                        "description": "可选：是否只返回存在阻塞项",
                    },
                    "urgency_days_max": {
                        "type": "integer",
                        "description": "可选：仅返回距需用日或交期不超过该天数的订单行",
                    },
                    "include_completed": {
                        "type": "boolean",
                        "description": "可选：是否包含已完成/已取消行，默认 false",
                    },
                },
            },
            handler=lambda args, auth: (
                session_context.tool_get_active_tracking_queue(
                    stage=args.get("stage"),
                    only_blocked=bool(args.get("only_blocked", False)),
                    urgency_days_max=(
                        int(args["urgency_days_max"])
                        if args.get("urgency_days_max") is not None
                        else None
                    ),
                    include_completed=bool(args.get("include_completed", False)),
                )
                if session_context is not None
                else _standalone_queue(erp_adapter, args, auth)
            ),
        )
    )

    registry.register(
        ReadOnlyTool(
            name="get_so_line_detail",
            description=(
                f"只读获取单条销售订单行（使用 {id_param}）的并行符方/样板确认、物料放行、"
                "当前阶段、阻塞原因与关联单据概况。"
            ),
            parameters_schema={
                "type": "object",
                "properties": {
                    "ref_id": {"type": "string", "description": "匿名追踪编号（如 ITEM-001）"},
                    "tracker_name": {"type": "string", "description": "追踪单据号（仅本地调试）"},
                },
                "required": [id_param],
            },
            handler=lambda args, auth: (
                session_context.tool_get_so_line_detail(
                    str(args.get("ref_id") or args.get("tracker_name") or ""),
                    auth_header=auth,
                )
                if session_context is not None
                else _standalone_detail(erp_adapter, args, auth)
            ),
        )
    )

    registry.register(
        ReadOnlyTool(
            name="get_workflow_return_history",
            description=(
                f"只读获取单条销售订单行（使用 {id_param}）的工作流流转历史、"
                "物料放行退回记录及 BOM 驳回历史。"
            ),
            parameters_schema={
                "type": "object",
                "properties": {
                    "ref_id": {"type": "string", "description": "匿名追踪编号（如 ITEM-001）"},
                    "tracker_name": {"type": "string", "description": "追踪单据号（仅本地调试）"},
                },
                "required": [id_param],
            },
            handler=lambda args, auth: (
                session_context.tool_get_workflow_return_history(
                    str(args.get("ref_id") or args.get("tracker_name") or ""),
                    auth_header=auth,
                )
                if session_context is not None
                else _standalone_history(erp_adapter, args, auth)
            ),
        )
    )

    registry.register(
        ReadOnlyTool(
            name="get_bom_version_diff",
            description=(
                f"只读对比指定销售订单行（使用 {id_param}）当前物料清单（BOM）"
                "相对上一被驳回版本的新增、删减和单耗变化。"
            ),
            parameters_schema={
                "type": "object",
                "properties": {
                    "ref_id": {"type": "string", "description": "匿名追踪编号（如 ITEM-001）"},
                    "bom_name": {"type": "string", "description": "BOM 编号（仅本地调试）"},
                },
                "required": [id_param] if session_context is not None else [],
            },
            handler=lambda args, auth: (
                session_context.tool_get_bom_version_diff(
                    str(args.get("ref_id") or args.get("tracker_name") or ""),
                    auth_header=auth,
                )
                if session_context is not None
                else _standalone_bom_diff(erp_adapter, args, auth)
            ),
        )
    )

    registry.register(
        ReadOnlyTool(
            name="get_net_shortage_and_pricing_status",
            description=(
                f"只读查询指定销售订单行（使用 {id_param}）的净缺口物料、需用日及"
                "缺价/缺供应商卡控状态（不含任何单价金额）。"
            ),
            parameters_schema={
                "type": "object",
                "properties": {
                    "ref_id": {"type": "string", "description": "匿名追踪编号（如 ITEM-001）"},
                    "tracker_name": {"type": "string", "description": "追踪单据号（仅本地调试）"},
                },
                "required": [id_param],
            },
            handler=lambda args, auth: (
                session_context.tool_get_net_shortage_and_pricing_status(
                    str(args.get("ref_id") or args.get("tracker_name") or ""),
                    auth_header=auth,
                )
                if session_context is not None
                else _standalone_shortage_pricing(erp_adapter, args, auth)
            ),
        )
    )

    registry.register(
        ReadOnlyTool(
            name="get_reminder_records",
            description=(
                f"只读查询指定销售订单行（使用 {id_param}）的单单独立催办计时器、"
                "已催次数、超时升级及发送记录。"
            ),
            parameters_schema={
                "type": "object",
                "properties": {
                    "ref_id": {"type": "string", "description": "匿名追踪编号（如 ITEM-001）"},
                    "tracker_name": {"type": "string", "description": "追踪单据号（仅本地调试）"},
                },
                "required": [id_param],
            },
            handler=lambda args, auth: (
                session_context.tool_get_reminder_records(
                    str(args.get("ref_id") or args.get("tracker_name") or ""),
                    auth_header=auth,
                )
                if session_context is not None
                else _standalone_reminders(erp_adapter, args, auth)
            ),
        )
    )
    return registry
