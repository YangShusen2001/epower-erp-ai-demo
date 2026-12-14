from __future__ import annotations

from ai_service.eval_suite import main as eval_main
from ai_service.eval_suite import run_eval_suite


def test_offline_ai_eval_suite_passes_all_benchmarks() -> None:
    report = run_eval_suite(live=False)
    assert report.mode == "offline"
    assert report.total_cases == 8
    assert report.passed_cases == 8, [c.model_dump() for c in report.cases if not c.passed]
    assert report.pass_rate == 1.0
    assert report.validation_pass_rate == 1.0
    assert report.tool_coverage_rate == 1.0
    assert report.rag_accuracy_rate == 1.0
    assert eval_main([]) == 0
