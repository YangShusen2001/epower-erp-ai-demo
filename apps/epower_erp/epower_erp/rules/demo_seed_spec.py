from __future__ import annotations

import os
from dataclasses import dataclass

from epower_erp.rules.rbac import BUSINESS_ROLES

DEFAULT_DEMO_PASSWORD_ENV = "DEMO_USER_PASSWORD"
DEFAULT_DEMO_PASSWORD_VALUE = "EpowerDemo!2026"


@dataclass(frozen=True)
class DemoUserSpec:
    role: str
    email: str
    full_name: str


@dataclass(frozen=True)
class DemoItemSpec:
    item_code: str
    item_name: str
    item_group: str
    stock_uom: str
    valuation_rate: float
    is_sales_item: int
    is_purchase_item: int


@dataclass(frozen=True)
class DemoBOMLineSpec:
    item_code: str
    qty: float
    uom: str


@dataclass(frozen=True)
class DemoSOScenarioSpec:
    seed_key: str
    customer: str
    item_code: str
    qty: float
    rate: float
    delivery_offset_days: int
    target_state: str
    description: str
    bom_items: tuple[DemoBOMLineSpec, ...]
    rejected_bom_items: tuple[DemoBOMLineSpec, ...] = ()
    reject_reason: str = ""
    backdate_minutes: int = 0


DEMO_USERS: tuple[DemoUserSpec, ...] = (
    DemoUserSpec("销售跟单", "sales@epower.local", "张销售（销售跟单）"),
    DemoUserSpec("研发工程", "rd.spec@epower.local", "李工程（研发工程）"),
    DemoUserSpec("研发项目", "rd.sample@epower.local", "王项目（研发项目）"),
    DemoUserSpec("工程文员", "doc.clerk@epower.local", "赵文员（工程文员）"),
    DemoUserSpec("结构工程师", "struct.eng@epower.local", "陈结构（结构工程师）"),
    DemoUserSpec("研发主管", "rd.lead@epower.local", "刘主管（研发主管）"),
    DemoUserSpec("计划员", "planner@epower.local", "周计划（计划员）"),
    DemoUserSpec("开发采购", "sourcing@epower.local", "吴开发（开发采购）"),
    DemoUserSpec("执行采购", "buyer@epower.local", "郑采购（执行采购）"),
)

DEMO_CUSTOMERS: tuple[str, ...] = (
    "华东精密机械有限公司",
    "华南智能家居科技有限公司",
    "苏州自动化装备客户",
)

DEMO_SUPPLIERS: tuple[str, ...] = (
    "华南金属材料供应商",
    "华东标准紧固件供应商",
    "深圳表面处理与密封件厂",
)

DEMO_FG_ITEMS: tuple[DemoItemSpec, ...] = (
    DemoItemSpec("FG-LOCK-01", "精密智能门锁外壳", "五金成品", "Nos", 85.0, 1, 0),
    DemoItemSpec("FG-HINGE-02", "重型304不锈钢合页", "五金成品", "Nos", 42.0, 1, 0),
    DemoItemSpec("FG-BRKT-03", "高抗振防松安装支架", "五金成品", "Nos", 68.0, 1, 0),
    DemoItemSpec("FG-LATCH-04", "工业机柜连杆门闩", "五金成品", "Nos", 95.0, 1, 0),
    DemoItemSpec("FG-RAIL-05", "加急重载抽屉滑轨", "五金成品", "Nos", 110.0, 1, 0),
)

DEMO_RM_ITEMS: tuple[DemoItemSpec, ...] = (
    DemoItemSpec("RM-STEEL-304", "304不锈钢板材", "五金原材料", "Kg", 24.0, 0, 1),
    DemoItemSpec("RM-ALU-6061", "6061铝合金型材", "五金原材料", "Kg", 28.0, 0, 1),
    DemoItemSpec("RM-SCREW-M4", "M4内六角不锈钢螺丝", "五金紧固件", "Nos", 0.45, 0, 1),
    DemoItemSpec("RM-NUT-M4", "M4尼龙防松螺母", "五金紧固件", "Nos", 0.35, 0, 1),
    DemoItemSpec("RM-SPRING-01", "高碳钢复位弹簧", "五金紧固件", "Nos", 1.8, 0, 1),
    DemoItemSpec("RM-GASKET-EPDM", "EPDM耐候密封垫片", "表面与密封辅材", "Nos", 1.2, 0, 1),
)

DEMO_OPENING_STOCK: dict[str, float] = {
    "RM-STEEL-304": 120.0,
    "RM-ALU-6061": 80.0,
    "RM-SCREW-M4": 500.0,
    "RM-NUT-M4": 60.0,
    "RM-SPRING-01": 40.0,
    "RM-GASKET-EPDM": 30.0,
}

DEMO_HISTORICAL_PRICES: tuple[tuple[str, str, float, str], ...] = (
    ("RM-STEEL-304", "华南金属材料供应商", 25.0, "Kg"),
    ("RM-ALU-6061", "华南金属材料供应商", 29.5, "Kg"),
    ("RM-SCREW-M4", "华东标准紧固件供应商", 0.5, "Nos"),
    ("RM-NUT-M4", "华东标准紧固件供应商", 0.4, "Nos"),
    ("RM-SPRING-01", "华东标准紧固件供应商", 2.0, "Nos"),
    ("RM-GASKET-EPDM", "深圳表面处理与密封件厂", 1.35, "Nos"),
)

DEMO_SO_SCENARIOS: tuple[DemoSOScenarioSpec, ...] = (
    DemoSOScenarioSpec(
        seed_key="DEMO-SEED-01",
        customer="华东精密机械有限公司",
        item_code="FG-LOCK-01",
        qty=30.0,
        rate=168.0,
        delivery_offset_days=12,
        target_state="completed_po",
        description="正常流转完成闭环：符方+样板+放行+BOM审核+PR净缺口+双供应商录价+拆PO提交",
        bom_items=(
            DemoBOMLineSpec("RM-STEEL-304", 2.0, "Kg"),
            DemoBOMLineSpec("RM-GASKET-EPDM", 2.0, "Nos"),
        ),
        backdate_minutes=0,
    ),
    DemoSOScenarioSpec(
        seed_key="DEMO-SEED-02",
        customer="华南智能家居科技有限公司",
        item_code="FG-HINGE-02",
        qty=80.0,
        rate=88.0,
        delivery_offset_days=10,
        target_state="parallel_waiting",
        description="并行等待场景：符方已通过、样板待确认，并预建草稿 BOM 供硬卡控演示",
        bom_items=(
            DemoBOMLineSpec("RM-STEEL-304", 1.2, "Kg"),
            DemoBOMLineSpec("RM-SCREW-M4", 6.0, "Nos"),
        ),
        backdate_minutes=45,
    ),
    DemoSOScenarioSpec(
        seed_key="DEMO-SEED-03",
        customer="苏州自动化装备客户",
        item_code="FG-BRKT-03",
        qty=60.0,
        rate=135.0,
        delivery_offset_days=8,
        target_state="bom_rejected",
        description="BOM驳回重审场景：初版漏配 RM-NUT-M4 被研发主管驳回，生成 v2 修订草稿等待修订",
        bom_items=(
            DemoBOMLineSpec("RM-STEEL-304", 1.5, "Kg"),
            DemoBOMLineSpec("RM-SCREW-M4", 4.0, "Nos"),
            DemoBOMLineSpec("RM-NUT-M4", 4.0, "Nos"),
        ),
        rejected_bom_items=(
            DemoBOMLineSpec("RM-STEEL-304", 1.5, "Kg"),
            DemoBOMLineSpec("RM-SCREW-M4", 4.0, "Nos"),
        ),
        reject_reason="振动工况下支架漏配 M4 防松螺母（RM-NUT-M4），请按防松 SOP 补齐后重审。",
        backdate_minutes=65,
    ),
    DemoSOScenarioSpec(
        seed_key="DEMO-SEED-04",
        customer="华东精密机械有限公司",
        item_code="FG-LATCH-04",
        qty=120.0,
        rate=152.0,
        delivery_offset_days=6,
        target_state="missing_price_gate",
        description="缺价卡控场景：PR 已生成，RM-ALU-6061 已录价，RM-SPRING-01 仍缺单价与供应商",
        bom_items=(
            DemoBOMLineSpec("RM-ALU-6061", 1.0, "Kg"),
            DemoBOMLineSpec("RM-SPRING-01", 2.0, "Nos"),
        ),
        backdate_minutes=90,
    ),
    DemoSOScenarioSpec(
        seed_key="DEMO-SEED-05",
        customer="苏州自动化装备客户",
        item_code="FG-RAIL-05",
        qty=50.0,
        rate=196.0,
        delivery_offset_days=1,
        target_state="urgent_tomorrow_escalated",
        description=(
            "明天需料紧急 + 超时升级场景：需用日为明天且部分缺价卡控，"
            "计时回拨 260 分钟触发升级留痕"
        ),
        bom_items=(
            DemoBOMLineSpec("RM-STEEL-304", 3.5, "Kg"),
            DemoBOMLineSpec("RM-NUT-M4", 8.0, "Nos"),
        ),
        backdate_minutes=260,
    ),
)


def resolve_demo_password(explicit: str | None = None) -> str:
    if explicit and explicit.strip():
        return explicit.strip()
    return os.environ.get(DEFAULT_DEMO_PASSWORD_ENV, "").strip() or DEFAULT_DEMO_PASSWORD_VALUE


def validate_demo_seed_spec() -> None:
    user_roles = [u.role for u in DEMO_USERS]
    assert set(user_roles) == set(BUSINESS_ROLES)
    assert len(DEMO_USERS) == 9
    assert len(DEMO_SO_SCENARIOS) == 5
    states = {s.target_state for s in DEMO_SO_SCENARIOS}
    assert states == {
        "completed_po",
        "parallel_waiting",
        "bom_rejected",
        "missing_price_gate",
        "urgent_tomorrow_escalated",
    }
