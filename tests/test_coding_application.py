"""
P2 (первый срез): `t_coding` — Application Benchmark через доверенный валидатор.
"""

from __future__ import annotations

import pytest

from baselogic.tests.plugins.t_coding import (
    REFERENCE_SOURCE,
    CodingTaskGenerator,
)

PROMPT_TASK = "t_coding"


@pytest.fixture(autouse=True)
def allow_process_backend(monkeypatch):
    """Нативное исполнение включается явно: контейнера в этом окружении нет."""
    monkeypatch.setenv("BC_ALLOW_UNSAFE_EXECUTION", "1")


def test_family_must_be_implemented():
    with pytest.raises(ValueError):
        CodingTaskGenerator(PROMPT_TASK, family="algorithm")
    CodingTaskGenerator(PROMPT_TASK, family="application")


def test_prompt_documents_every_command():
    gen = CodingTaskGenerator(PROMPT_TASK, seed=1)
    prompt = gen.generate()["prompt"]
    for command in ("add(", "remove(", "total()", "coupon(", "checkout()"):
        assert command in prompt
    assert "solve(command, *args)" in prompt


def test_same_seed_reproduces_case_and_ops():
    first = CodingTaskGenerator(PROMPT_TASK, seed=7).generate()
    second = CodingTaskGenerator(PROMPT_TASK, seed=7).generate()
    assert first["expected_output"]["case"]["case_id"] == second["expected_output"]["case"]["case_id"]
    assert first["expected_output"]["ops"] == second["expected_output"]["ops"]


def test_case_index_changes_the_scenario():
    gen = CodingTaskGenerator(PROMPT_TASK, seed=7)
    first = gen.generate()["expected_output"]["case"]["case_id"]
    second = gen.generate()["expected_output"]["case"]["case_id"]
    assert first != second


def test_reference_implementation_scores_full_marks():
    gen = CodingTaskGenerator(PROMPT_TASK, seed=3)
    case = gen.generate()
    result = gen.verify("```python\n" + REFERENCE_SOURCE + "\n```", case["expected_output"])
    assert result["status"] == "PASS", result["details"]
    assert result["score"] == 1.0
    assert result["details"]["validator"] == "jsonl_reference"
    assert result["details"]["family"] == "application"


def test_empty_stub_fails_completely():
    gen = CodingTaskGenerator(PROMPT_TASK, seed=3)
    case = gen.generate()
    result = gen.verify(
        "```python\ndef solve(command, *args):\n    return None\n```", case["expected_output"]
    )
    assert result["status"] == "FAIL"
    assert result["score"] == 0.0


def test_partial_implementation_gets_partial_score():
    gen = CodingTaskGenerator(PROMPT_TASK, seed=3)
    case = gen.generate()
    partial = (
        "```python\n"
        "items = {}\n"
        "def solve(command, *args):\n"
        "    if command == 'total':\n"
        "        return round(sum(p * q for p, q in items.values()), 2)\n"
        "    return 'error'\n"
        "```"
    )
    result = gen.verify(partial, case["expected_output"])
    assert result["status"] in {"PARTIAL", "FAIL"}
    assert 0.0 <= result["score"] < 1.0


def test_verification_is_infra_error_without_execution_mode(monkeypatch):
    monkeypatch.delenv("BC_ALLOW_UNSAFE_EXECUTION", raising=False)
    gen = CodingTaskGenerator(PROMPT_TASK, seed=3)
    case = gen.generate()
    result = gen.verify("```python\n" + REFERENCE_SOURCE + "\n```", case["expected_output"])
    assert result["is_correct"] is False
    assert result["status"] == "INFRA_ERROR"
    assert result["details"]["execution_status"] == "ISOLATION_UNAVAILABLE"


def test_expected_values_are_not_part_of_the_generated_case():
    """В кейсе (и, значит, в сырых результатах) нет эталонных значений и score."""
    gen = CodingTaskGenerator(PROMPT_TASK, seed=11)
    case = gen.generate()
    payload = case["expected_output"]
    assert set(payload) == {"case", "ops"}
    serialized = repr(payload)
    for forbidden in ("oracle", "score", "mismatch", "passed"):
        assert forbidden not in serialized
    # В кейсе хранятся только входные операции сценария.
    assert payload["case"]["expected"] == {"ops": payload["ops"]}
