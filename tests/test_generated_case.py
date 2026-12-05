"""
Контрактные тесты GeneratedCase / VerificationResult и интеграции с рейтингом.
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from baselogic.core.generated_case import (
    CASE_SCHEMA_VERSION,
    STATUS_FAIL,
    STATUS_INFRA_ERROR,
    STATUS_NOT_VERIFIED,
    STATUS_PARTIAL,
    STATUS_PASS,
    UNRATED_STATUSES,
    GeneratedCase,
    VerificationResult,
    derive_seed,
    stable_id,
)
from baselogic.core.reporter import Reporter

CASE_PARAMS = dict(
    task_id="t_instructions_code",
    generator_version="1.0.0",
    base_seed=42,
    language="python",
    prompt="Напиши функцию solve",
    expected={"function_name": "solve"},
)


# --- GeneratedCase: детерминизм и стабильные идентификаторы -------------------


def _make(case_index: int, **overrides) -> GeneratedCase:
    params = dict(CASE_PARAMS)
    params.update(overrides)
    return GeneratedCase.create(case_index=case_index, **params)


def test_same_parameters_produce_identical_case():
    first = _make(0)
    second = _make(0)
    assert first.case_id == second.case_id
    assert first.seed == second.seed
    assert first.to_json() == second.to_json()


def test_different_case_index_produces_different_case():
    assert _make(0).case_id != _make(1).case_id
    assert _make(0).seed != _make(1).seed


def test_case_is_independent_of_generation_order():
    indexes = [0, 1, 2, 3, 4]
    forward = [_make(i).case_id for i in indexes]
    backward = [_make(i).case_id for i in reversed(indexes)][::-1]
    assert forward == backward


def test_case_is_independent_of_global_random_state():
    import random

    random.seed(1)
    baseline = _make(3)
    for _ in range(100):
        random.random()
    assert _make(3).case_id == baseline.case_id


def test_case_contains_version_and_schema():
    case = _make(0)
    assert case.schema_version == CASE_SCHEMA_VERSION
    assert case.generator_version == CASE_PARAMS["generator_version"]
    assert case.case_id == stable_id(
        "case",
        CASE_SCHEMA_VERSION,
        case.task_id,
        case.generator_version,
        case.seed,
        case.language,
        case.prompt,
    )


def test_case_serialization_roundtrip():
    case = _make(7, metadata={"difficulty": "hard"})
    assert GeneratedCase.from_dict(case.to_dict()) == case
    assert GeneratedCase.from_json(case.to_json()) == case
    assert json.loads(case.to_json())["case_id"] == case.case_id


def test_case_rng_is_deterministic():
    first = _make(0).rng().sample(range(100), 5)
    second = _make(0).rng().sample(range(100), 5)
    assert first == second


def test_derive_seed_is_stable_and_namespaced():
    assert derive_seed(42, "a", 0) == derive_seed(42, "a", 0)
    assert derive_seed(42, "a", 0) != derive_seed(42, "a", 1)
    assert derive_seed(42, "a", 0) != derive_seed(43, "a", 0)
    assert 0 <= derive_seed(42, "a", 0) < 2**31


# --- VerificationResult: статусы и частичный балл -----------------------------


def test_status_factories_and_rating_flag():
    assert VerificationResult.passed().status == STATUS_PASS
    assert VerificationResult.passed().is_correct is True
    assert VerificationResult.partial(0.5).status == STATUS_PARTIAL
    assert VerificationResult.partial(0.5).is_rated is True
    assert VerificationResult.failed("bad").is_correct is False
    assert VerificationResult.not_verified("no test").is_rated is False
    assert VerificationResult.infra_error("no compiler").is_rated is False
    assert VerificationResult.infra_error("x").status in UNRATED_STATUSES


@pytest.mark.parametrize("score", [-0.1, 1.1])
def test_out_of_range_score_is_rejected(score):
    with pytest.raises(ValueError):
        VerificationResult(status=STATUS_PARTIAL, score=score)


@pytest.mark.parametrize("score", [0.0, 1.0])
def test_partial_requires_strictly_between_zero_and_one(score):
    with pytest.raises(ValueError):
        VerificationResult.partial(score)


def test_unknown_status_is_rejected():
    with pytest.raises(ValueError):
        VerificationResult(status="MAYBE", score=0.0)


def test_verify_dict_stays_compatible_with_runner_contract():
    payload = VerificationResult.partial(
        0.5, checks=[{"name": "structure", "passed": True}], diagnostics={"level": "execution"}
    ).to_verify_dict()
    assert payload["is_correct"] is False
    assert payload["status"] == STATUS_PARTIAL
    assert payload["score"] == 0.5
    assert payload["details"]["level"] == "execution"
    assert payload["details"]["checks"][0]["name"] == "structure"


def test_result_serialization():
    result = VerificationResult.infra_error("нет kotlinc", diagnostics={"language": "kotlin"})
    assert result.to_dict()["status"] == STATUS_INFRA_ERROR
    assert result.to_dict()["diagnostics"]["language"] == "kotlin"


# --- Рейтинг: инфраструктурные записи исключаются, история не меняется -------


def _record(model="m", test_id="t", is_correct=True, status=None):
    record = {"model_name": model, "test_id": test_id, "is_correct": is_correct}
    if status is not None:
        record["verification_status"] = status
    return record


def test_reporter_keeps_historical_rows_without_status():
    data = pd.DataFrame([_record() for _ in range(3)])
    assert len(Reporter._exclude_unrated(data)) == 3


def test_reporter_excludes_unrated_rows_only():
    data = pd.DataFrame(
        [
            _record(),                                  # старая запись без статуса
            _record(status=STATUS_PASS),
            _record(status=STATUS_FAIL),
            _record(is_correct=False, status=STATUS_INFRA_ERROR),
            _record(is_correct=False, status=STATUS_NOT_VERIFIED),
        ]
    )
    kept = Reporter._exclude_unrated(data)
    assert len(kept) == 3
    assert set(kept["verification_status"].fillna("legacy")) == {"legacy", STATUS_PASS, STATUS_FAIL}


def test_reporter_excludes_unrated_rows_from_disk(tmp_path: Path):
    rated = [_record(status=STATUS_PASS), _record(is_correct=False, status=STATUS_FAIL)]
    unrated = [_record(is_correct=False, status=STATUS_INFRA_ERROR)]
    (tmp_path / "run.json").write_text(json.dumps(rated + unrated), encoding="utf-8")

    loaded = Reporter(tmp_path)._load_all_results()
    assert len(loaded) == 2
    assert STATUS_INFRA_ERROR not in set(loaded["verification_status"])


def test_historical_results_are_loaded_unchanged():
    results_dir = Path(__file__).resolve().parent.parent / "results" / "raw"
    if not results_dir.exists():
        pytest.skip("нет каталога с историческими результатами")

    expected = 0
    eliminated = 0
    for path in sorted(results_dir.glob("*.json")):
        try:
            frame = pd.read_json(path)
        except Exception:
            continue  # пустой/битый файл истории — так же игнорируется Reporter'ом
        expected += len(frame)
        # записи с инфраструктурными статусами и небезопасным исполнением
        # Reporter исключает из рейтинга — это ожидаемое поведение, а не потеря
        if "verification_status" in frame.columns:
            eliminated += int(frame["verification_status"].isin(UNRATED_STATUSES).sum())
        if "unsafe_execution" in frame.columns:
            unsafe = frame["unsafe_execution"].fillna(False).astype(bool)
            eliminated += int(unsafe.sum())

    loaded = Reporter(results_dir)._load_all_results()
    assert len(loaded) == expected - eliminated
    assert expected > 0
    # ни одна историческая запись не отброшена фильтром статусов
    if "verification_status" in loaded.columns:
        assert not loaded["verification_status"].isin(UNRATED_STATUSES).any()
