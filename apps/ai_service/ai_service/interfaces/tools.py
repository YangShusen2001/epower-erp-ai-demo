from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from ai_service.interfaces.erp import ERPAdapter


class ToolExecutionError(Exception):
    """Raised when a tool invocation violates read-only or call-budget rules."""


class ToolCallTrace(BaseModel):
    tool_name: str
    arguments_summary: str
    ok: bool
    latency_ms: int
    error: str | None = None


@dataclass(frozen=True, slots=True)
class ReadOnlyTool:
    """Strict read-only tool definition registered for AI multi-tool invocation."""

    name: str
    description: str
    parameters_schema: dict[str, Any]
    handler: Callable[[dict[str, Any], str | None], Any]
    read_only: bool = True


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
            )
            return result, trace
        except Exception as exc:
            trace = ToolCallTrace(
                tool_name=name,
                arguments_summary=_summarize_args(args_dict),
                ok=False,
                latency_ms=int((time.perf_counter() - start) * 1000),
                error=str(exc),
            )
            return {"error": str(exc)}, trace


def build_default_tool_registry(
    erp_adapter: ERPAdapter,
    *,
    max_tool_calls: int = 8,
) -> ToolRegistry:
    """Register strictly read-only ERPNext lookup tools onto a ToolRegistry."""
    registry = ToolRegistry(max_tool_calls=max_tool_calls)

    registry.register(
        ReadOnlyTool(
            name="list_so_line_trackers",
            description=(
                "只读查询销售订单行（SO Line）追踪列表，可按销售订单号、当前阶段或客户过滤。"
            ),
            parameters_schema={
                "type": "object",
                "properties": {
                    "sales_order": {"type": "string"},
                    "current_stage": {"type": "string"},
                    "customer": {"type": "string"},
                },
            },
            handler=lambda args, auth: erp_adapter.list_trackers(
                sales_order=args.get("sales_order"),
                current_stage=args.get("current_stage"),
                customer=args.get("customer"),
                auth_header=auth,
            ),
        )
    )
    registry.register(
        ReadOnlyTool(
            name="get_so_line_tracker_detail",
            description="只读获取单条销售订单行（SO Line Tracker）的并行确认、阻塞原因与流转历史。",
            parameters_schema={
                "type": "object",
                "properties": {"tracker_name": {"type": "string"}},
                "required": ["tracker_name"],
            },
            handler=lambda args, auth: erp_adapter.get_tracker_detail(
                str(args.get("tracker_name") or ""),
                auth_header=auth,
            ),
        )
    )
    registry.register(
        ReadOnlyTool(
            name="get_pr_pricing_workbench",
            description="只读获取指定追踪行的采购请购单（PR）缺口物料、已录单价及历史参考价格。",
            parameters_schema={
                "type": "object",
                "properties": {"tracker_name": {"type": "string"}},
                "required": ["tracker_name"],
            },
            handler=lambda args, auth: erp_adapter.get_pr_pricing_workbench(
                str(args.get("tracker_name") or ""),
                auth_header=auth,
            ),
        )
    )
    registry.register(
        ReadOnlyTool(
            name="get_bom_version_diff",
            description="只读对比指定物料清单（BOM）与上一被驳回版本的新增、删除和单耗变化。",
            parameters_schema={
                "type": "object",
                "properties": {"bom_name": {"type": "string"}},
                "required": ["bom_name"],
            },
            handler=lambda args, auth: erp_adapter.get_bom_version_diff(
                str(args.get("bom_name") or ""),
                auth_header=auth,
            ),
        )
    )
    registry.register(
        ReadOnlyTool(
            name="get_reminder_status",
            description="只读查询指定销售订单行的单单独立催办计时器及发送记录。",
            parameters_schema={
                "type": "object",
                "properties": {"tracker_name": {"type": "string"}},
                "required": ["tracker_name"],
            },
            handler=lambda args, auth: erp_adapter.get_reminder_status(
                str(args.get("tracker_name") or ""),
                auth_header=auth,
            ),
        )
    )
    return registry
