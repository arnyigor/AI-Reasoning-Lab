"""
P2.1 (Фаза 5): отдельные метрики Coding Generator и совместимость истории.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from baselogic.core.reporter import Reporter


def _record(model: str, template_id: str, difficulty: str, correct: bool, score: float, status: str = "PASS"):
    return {
        "model_name": model,
        "test_id": "t_coding",
        "is_correct": correct,
        "score": score,
        "verification_status": status,
        "template_id": template_id,
        "difficulty": difficulty,
        "test_family": "application",
        "execution_time_ms": 100,
    }


@pytest.fixture()
def reporter(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    rows = [
        _record("m1", "inventory", "L1", True, 1.0),
        _record("m1", "inventory", "L2", False, 0.75, "PARTIAL"),
        _record("m1", "scheduler", "L1", True, 1.0),
        _record("m2", "inventory", "L1", False, 0.5, "PARTIAL"),
        _record("m2", "booking", "L3", True, 1.0),
        # инфраструктурная запись не должна попадать в метрики
        _record("m2", "booking", "L3", False, 0.0, "INFRA_ERROR"),
    ]
    (raw / "run.json").write_text(json.dumps(rows), encoding="utf-8")
    instance = Reporter(raw)
    instance.all_results = instance._load_all_results()
    return instance


def test_coding_metrics_are_computed_separately(reporter):
    tables = reporter._coding_metrics_tables()
    assert tables is not None
    assert tables["matrix_pairs"] == 4
    overall = tables["overall"].set_index("Модель")
    # m1: 2 из 3 кейсов пройдены полностью, средний балл (1.0 + 0.75 + 1.0) / 3
    assert overall.loc["m1", "pass_rate"] == pytest.approx(2 / 3)
    assert overall.loc["m1", "mean_score"] == pytest.approx(2.75 / 3)
    assert overall.loc["m1", "Coverage"] == pytest.approx(0.75)
    assert overall.loc["m2", "Coverage"] == pytest.approx(0.5)
    for title in ("Семейство", "Шаблон", "Уровень сложности"):
        assert title in tables


def test_coding_metrics_markdown_block(reporter):
    pytest.importorskip("tabulate", reason="markdown-таблицы требуют tabulate")
    section = reporter._generate_coding_metrics()
    assert "Метрики Coding Generator" in section
    assert "66.7%" in section
    assert "0.917" in section


def test_coding_metrics_exclude_infra_rows(reporter):
    kept = reporter.all_results
    assert len(kept) == 5  # INFRA_ERROR вырезан фильтром рейтинга
    assert "INFRA_ERROR" not in set(kept["verification_status"])


def test_coding_metrics_are_not_mixed_with_trust_score_table(reporter):
    pytest.importorskip("tabulate", reason="markdown-таблицы требуют tabulate")
    report = reporter.generate_leaderboard_report()
    coding_index = report.index("Метрики Coding Generator")
    trust_index = report.index("Trust Score")
    assert trust_index < coding_index


def test_historical_results_produce_no_coding_section(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    legacy = [
        {
            "model_name": "old",
            "test_id": "t01_simple_logic_1",
            "is_correct": True,
            "execution_time_ms": 12,
        }
    ]
    (raw / "legacy.json").write_text(json.dumps(legacy), encoding="utf-8")
    instance = Reporter(raw)
    instance.all_results = instance._load_all_results()
    assert instance._coding_metrics_tables() is None
    assert instance._generate_coding_metrics() == ""


def test_missing_template_columns_do_not_break_report(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "legacy.json").write_text(
        json.dumps([{"model_name": "old", "test_id": "t", "is_correct": False}]), encoding="utf-8"
    )
    instance = Reporter(raw)
    instance.all_results = instance._load_all_results()
    assert instance._coding_metrics_tables() is None
    assert instance._generate_coding_metrics() == ""
