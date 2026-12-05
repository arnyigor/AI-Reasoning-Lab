"""
P2.2 (Фаза 4): отчёт по пилоту — классификация ошибок и агрегаты.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import scripts.coding_pilot_report as report


MANIFEST = {
    "manifest_id": "test-manifest",
    "generator_version": "2.2.0",
    "validator_version": "1.2.0",
    "scoring_policy_version": "1.0.0",
    "cases": [
        {
            "case_id": "test-manifest:00",
            "template_id": "cart",
            "difficulty": "L1",
            "family": "component",
            "requires_persistence": False,
            "ops_count": 10,
        },
        {
            "case_id": "test-manifest:01",
            "template_id": "inventory",
            "difficulty": "L3",
            "family": "application",
            "requires_persistence": True,
            "ops_count": 20,
        },
    ],
}


def _record(model, case_id, status, correct, score, details=None, manifest_id="test-manifest"):
    return {
        "model_name": model,
        "manifest_id": manifest_id,
        "manifest_case_id": case_id,
        "verification_status": status,
        "is_correct": correct,
        "score": score,
        "details": details or {},
        "execution_time_ms": 250,
        "performance_metrics": {"eval_count": 500},
    }


def test_classify_error_kinds():
    cases = {case["case_id"]: case for case in MANIFEST["cases"]}
    assert report.classify(_record("m", "test-manifest:00", "INFRA_ERROR", False, 0.0), cases["test-manifest:00"]) == "infra"
    assert report.classify(_record("m", "test-manifest:00", "PASS", True, 1.0, {"level": "extraction"}), cases["test-manifest:00"]) == "format"
    assert report.classify(
        _record("m", "test-manifest:00", "FAIL", False, 0.0, {"level": "execution", "execution_status": "COMPILE_ERROR"}),
        cases["test-manifest:00"],
    ) == "compile"
    assert report.classify(
        _record("m", "test-manifest:00", "FAIL", False, 0.0, {"level": "execution", "execution_status": "TIMEOUT"}),
        cases["test-manifest:00"],
    ) == "execution"
    # нарушение бизнес-правила на кейсе без персистентности
    assert report.classify(
        _record("m", "test-manifest:00", "PARTIAL", False, 0.5, {"level": "functional", "mismatches": [{"op_id": 1}]}),
        cases["test-manifest:00"],
    ) == "business_rule"
    # на кейсе L3 провал во втором батче — ошибка персистентности
    assert report.classify(
        _record("m", "test-manifest:01", "PARTIAL", False, 0.5, {"level": "functional", "mismatches": [{"op_id": 15}]}),
        cases["test-manifest:01"],
    ) == "persistence"


def test_summarise_counts_and_coverage():
    records = [
        _record("m1", "test-manifest:00", "PASS", True, 1.0),
        _record("m1", "test-manifest:01", "PARTIAL", False, 0.5, {"level": "functional", "mismatches": [{"op_id": 15}]}),
        _record("m1", "test-manifest:00", "INFRA_ERROR", False, 0.0),
        _record("m1", "test-manifest:01", "PASS", True, 1.0, manifest_id="other-manifest"),
    ]
    summary = report.summarise(records, MANIFEST)
    stats = summary["by_model"]["m1"]
    assert stats["cases"] == 2  # запись другого манифеста отброшена
    assert stats["passed"] == 1
    assert stats["score_sum"] == pytest.approx(1.5)
    assert len(stats["pairs"]) == 2
    assert stats["errors"]["infra"] == 1
    assert stats["errors"]["persistence"] == 1
    assert stats["families"]["component"] == [1, 1.0]
    assert stats["difficulties"]["L3"] == [1, 0.5]
    assert stats["tokens"] == [500, 500]


def test_render_contains_required_sections():
    records = [_record("m1", "test-manifest:00", "PASS", True, 1.0)]
    summary = report.summarise(records, MANIFEST)
    text = report.render(summary, MANIFEST)
    for section in (
        "Pass Rate",
        "Mean Score",
        "Coverage",
        "## Семейство",
        "## Шаблон/уровень",
        "## Уровень",
        "## Ошибки по классам",
        "## Время и токены",
    ):
        assert section in text
    assert "m1" in text


def test_load_records_reads_json_lists(tmp_path):
    (tmp_path / "a.json").write_text(json.dumps([_record("m1", "test-manifest:00", "PASS", True, 1.0)]), encoding="utf-8")
    (tmp_path / "b.json").write_text("не json", encoding="utf-8")
    records = report.load_records(tmp_path)
    assert len(records) == 1


def test_cli_runs_on_empty_results(tmp_path, capsys):
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(MANIFEST), encoding="utf-8")
    results = tmp_path / "raw"
    results.mkdir()
    code = report.main(["--manifest", str(manifest_path), "--results", str(results)])
    assert code == 0
    out = capsys.readouterr().out
    assert "Пасс" not in out and "Pass Rate" in out
