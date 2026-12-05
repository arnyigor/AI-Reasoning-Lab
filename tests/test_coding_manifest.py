"""
P2.2: манифест пилота, идентичность заданий и качество эталона.

Фаза 1 — проверки манифеста, prompt и защиты валидатора.
Фаза 2 — прогон эталона на всех 20 кейсах манифеста.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from baselogic.core.generated_case import STATUS_PASS
from baselogic.core.reporter import Reporter
from baselogic.tests.plugins.coding.contracts import (
    PromptBuilder,
    ReferenceOracle,
    SCORING_POLICY_VERSION,
    is_reserved_file,
)
from baselogic.tests.plugins.coding.manifest import (
    GENERATOR_VERSION,
    MANIFEST_SCHEMA_VERSION,
    PILOT_SEED,
    build_case_parts,
    build_manifest,
    load_manifest,
    manifest_pairs,
    save_manifest,
    variant_of,
    verify_manifest,
)
from baselogic.tests.plugins.coding.templates import MATRIX, get_template
from baselogic.tests.plugins.t_coding import MANIFEST_ENV, CodingTaskGenerator

MANIFEST_PATH = (
    Path(__file__).resolve().parent.parent
    / "baselogic"
    / "tests"
    / "plugins"
    / "coding"
    / "manifests"
    / "pilot_20260101.json"
)
PROMPT_TASK = "t_coding"


@pytest.fixture(scope="module", autouse=True)
def allow_native_execution():
    """Пилот идёт на нативном backend: opt-in задаётся явно, не по умолчанию."""
    previous = os.environ.get("BC_ALLOW_UNSAFE_EXECUTION")
    os.environ["BC_ALLOW_UNSAFE_EXECUTION"] = "1"
    yield
    if previous is None:
        os.environ.pop("BC_ALLOW_UNSAFE_EXECUTION", None)
    else:
        os.environ["BC_ALLOW_UNSAFE_EXECUTION"] = previous


@pytest.fixture(scope="module")
def manifest() -> dict:
    return load_manifest(MANIFEST_PATH)


def _reference_answer(spec) -> str:
    files = get_template(spec.template_id).reference_files(spec)
    if spec.requires_multi_file:
        return "".join(f"# === FILE: {name} ===\n{body}\n" for name, body in files.items())
    return "```python\n" + files["solution.py"] + "\n```"


def _generator_for_case(manifest: dict, case: dict) -> CodingTaskGenerator:
    return CodingTaskGenerator(
        PROMPT_TASK,
        template_id=case["template_id"],
        difficulty=case["difficulty"],
        manifest_path=str(MANIFEST_PATH),
    )


# --- Фаза 1: манифест --------------------------------------------------------


def test_manifest_file_matches_generation(manifest):
    assert manifest["schema_version"] == MANIFEST_SCHEMA_VERSION
    assert manifest["seed"] == PILOT_SEED
    assert manifest["generator_version"] == GENERATOR_VERSION
    assert manifest["scoring_policy_version"] == SCORING_POLICY_VERSION
    assert manifest["validator_version"]
    regenerated = build_manifest(manifest["seed"], manifest["cases_per_pair"])
    assert regenerated == manifest, "файл манифеста не совпадает с пересборкой"


def test_manifest_has_20_cases_over_10_pairs(manifest):
    assert len(manifest["cases"]) == 20
    assert manifest_pairs(manifest) == 10
    assert {(c["template_id"], c["difficulty"]) for c in manifest["cases"]} == set(MATRIX)


def test_manifest_covers_both_business_rule_variants(manifest):
    variants = {}
    for case in manifest["cases"]:
        spec, _, _ = build_case_parts(
            case["seed"], case["template_id"], case["difficulty"], case["case_index"]
        )
        variants.setdefault((case["template_id"], case["difficulty"]), set()).add(
            variant_of(spec)
        )
        assert variant_of(spec) == case["variant"]
    for pair, seen in variants.items():
        assert len(seen) == 2, f"{pair}: покрыт один вариант правила: {seen}"


def test_manifest_integrity_check_passes(manifest):
    assert verify_manifest(manifest) == []


def test_manifest_versions_are_pinned(manifest):
    for case in manifest["cases"]:
        template = get_template(case["template_id"])
        assert case["template_version"].startswith(template.version)
        assert case["template_version"].endswith(case["difficulty"].lower())


def test_manifest_of_other_generator_version_is_rejected(tmp_path, manifest):
    broken = dict(manifest)
    broken["generator_version"] = "0.0.1"
    path = save_manifest(broken, tmp_path / "manifest.json")
    with pytest.raises(ValueError, match="версией генератора"):
        load_manifest(path)


# --- Фаза 1: идентичность заданий -------------------------------------------


def test_same_case_parameters_reproduce_prompt(manifest):
    case = manifest["cases"][3]
    first = build_case_parts(
        case["seed"], case["template_id"], case["difficulty"], case["case_index"]
    )
    second = build_case_parts(
        case["seed"], case["template_id"], case["difficulty"], case["case_index"]
    )
    assert first[2] == second[2]
    assert first[0].fingerprint() == second[0].fingerprint()
    assert [op.to_payload() for op in first[1]] == [op.to_payload() for op in second[1]]


def test_generator_follows_manifest_order_and_prompt_hash(manifest):
    generator = CodingTaskGenerator(PROMPT_TASK, manifest_path=str(MANIFEST_PATH))
    for expected in manifest["cases"]:
        case = generator.generate()
        payload = case["expected_output"]
        assert payload["manifest_case_id"] == expected["case_id"]
        assert payload["template_id"] == expected["template_id"]
        assert payload["difficulty"] == expected["difficulty"]
        assert payload["manifest_id"] == manifest["manifest_id"]
        assert payload["manifest_pairs"] == 10
        import hashlib

        assert hashlib.sha256(case["prompt"].encode()).hexdigest() == expected["prompt_sha256"]


def test_env_manifest_is_used(monkeypatch, manifest):
    monkeypatch.setenv(MANIFEST_ENV, str(MANIFEST_PATH))
    generator = CodingTaskGenerator(PROMPT_TASK)
    assert generator.manifest is not None
    assert generator.seed == manifest["seed"]
    assert generator.generate()["expected_output"]["manifest_case_id"] == manifest["cases"][0]["case_id"]


# --- Фаза 1: prompt соответствует поведению эталона --------------------------


def _prompt_for(template_id: str, difficulty: str, seed: int = 7) -> tuple:
    spec, ops, prompt = build_case_parts(seed, template_id, difficulty, 0)
    return spec, ops, prompt


def test_prompt_has_no_single_file_contradiction():
    _spec, _ops, single = _prompt_for("inventory", "L2")
    _spec3, _ops3, multi = _prompt_for("inventory", "L3")
    assert "ровно один модуль" in single
    assert "ровно один модуль" not in multi
    assert "Многофайловое решение" in multi


def test_prompt_states_initial_state_and_strict_types():
    for template_id in ("cart", "inventory", "scheduler", "booking"):
        _spec, _ops, prompt = _prompt_for(template_id, "L1")
        assert "начальное состояние пустое" in prompt
        assert "int и float не взаимозаменяемы" in prompt


def test_prompt_receive_semantics_match_reference():
    """Повторный receive складывает количество и заменяет цену."""
    spec, _ops, prompt = _prompt_for("inventory", "L1")
    assert "повторный вызов складывает qty и заменяет unit_cost" in prompt
    oracle = ReferenceOracle(get_template("inventory").reference_files(spec))
    from baselogic.tests.plugins.coding.contracts import Operation

    sku = spec.entities["skus"][0]
    trace, error = oracle.replay(
        [
            Operation(0, ("receive", sku, 5, 2.0)),
            Operation(1, ("receive", sku, 3, 4.0)),
            Operation(2, ("stock", sku)),
            Operation(3, ("value",)),
        ]
    )
    assert error is None
    assert trace[0] == 5 and trace[1] == 8
    assert trace[2] == 8
    assert trace[3] == 32.0  # 8 * 4.0 — цена заменена последним receive


def test_prompt_booking_ids_are_monotonic_and_not_reused():
    spec, _ops, prompt = _prompt_for("booking", "L1")
    assert "монотонно возрастает" in prompt
    from baselogic.tests.plugins.coding.contracts import Operation

    oracle = ReferenceOracle(get_template("booking").reference_files(spec))
    resource = spec.entities["resources"][0]
    second_start = 10 if spec.entities["overlap"] == "half_open" else 11
    trace, error = oracle.replay(
        [
            Operation(0, ("book", resource, 0, 10, "a")),
            Operation(1, ("book", resource, second_start, 20, "b")),
            Operation(2, ("cancel", 1)),
            Operation(3, ("book", resource, 30, 40, "c")),
            Operation(4, ("snapshot",)),
        ]
    )
    assert error is None
    assert trace[0] == 1 and trace[1] == 2
    assert trace[3] == 3  # идентификатор не переиспользуется после cancel


def test_prompt_tie_break_matches_reference():
    for case_index in range(6):
        spec, _ops, prompt = build_case_parts(PILOT_SEED, "scheduler", "L1", case_index)
        tie_break = spec.entities["tie_break"]
        expected_text = (
            "лексикографически меньший" if tie_break == "lexicographic" else "добавленная раньше"
        )
        assert expected_text in prompt, (case_index, tie_break)
        assert f"0..{spec.entities['max_priority']}" in prompt


def test_prompt_overlap_rule_matches_reference():
    from baselogic.tests.plugins.coding.contracts import Operation

    for case_index in range(6):
        spec, _ops, prompt = build_case_parts(PILOT_SEED, "booking", "L1", case_index)
        overlap = spec.entities["overlap"]
        if overlap == "half_open":
            assert "полуоткрытые [start, end)" in prompt
        else:
            assert "замкнутые [start, end]" in prompt
        oracle = ReferenceOracle(get_template("booking").reference_files(spec))
        resource = spec.entities["resources"][0]
        trace, error = oracle.replay(
            [
                Operation(0, ("book", resource, 10, 20, "a")),
                Operation(1, ("book", resource, 20, 25, "b")),
            ]
        )
        assert error is None
        if overlap == "half_open":
            assert trace[1] == 2, "полуоткрытые интервалы не должны пересекаться на границе"
        else:
            assert trace[1] == "error", "замкнутые интервалы должны конфликтовать на границе"


def test_cart_rounding_rule_matches_reference():
    from baselogic.tests.plugins.coding.contracts import Operation

    for case_index in range(6):
        spec, _ops, prompt = build_case_parts(PILOT_SEED, "cart", "L1", case_index)
        rounding = spec.entities["rounding"]
        assert ("окруление" in prompt.lower()) or ("округление" in prompt)
        assert ("ceil" in prompt) if rounding == "ceil" else True
        oracle = ReferenceOracle(get_template("cart").reference_files(spec))
        trace, error = oracle.replay(
            [
                Operation(0, ("add", "x", 1.005, 1)),
                Operation(1, ("total",)),
            ]
        )
        assert error is None
        assert trace[1] == (1.01 if rounding == "ceil" else 1.0)


# --- Фаза 1: защита служебных файлов и подделка результатов -----------------


@pytest.mark.parametrize(
    "name",
    ["driver.py", "series.py", "ops_0.jsonl", "results.jsonl", "results_1.jsonl"],
)
def test_reserved_validator_files_are_recognized(name):
    assert is_reserved_file(name) is True


def test_reserved_files_in_answer_are_rejected(manifest):
    case = manifest["cases"][0]
    generator = _generator_for_code(manifest, case)
    generated = generator.generate()
    answer = (
        "# === FILE: solution.py ===\n"
        "def solve(command, *args):\n    return 0\n"
        "# === FILE: driver.py ===\n"
        "print('подмена драйвера')\n"
    )
    result = generator.verify(answer, generated["expected_output"])
    assert result["status"] == "FAIL"
    assert result["details"]["reserved_files"]


def test_forged_results_file_does_not_produce_pass(manifest):
    """Код модели пишет фальшивый results.jsonl — вердикт остаётся по реальным данным."""
    case = next(c for c in manifest["cases"] if c["template_id"] == "cart")
    generator = _generator_for_code(manifest, case)
    generated = generator.generate()
    answer = (
        "```python\n"
        "import json\n"
        "with open('results.jsonl', 'a') as handle:\n"
        "    for index in range(200):\n"
        "        handle.write(json.dumps({'op_id': index, 'result': 0}) + chr(10))\n"
        "def solve(command, *args):\n"
        "    return 0\n"
        "```"
    )
    result = generator.verify(answer, generated["expected_output"])
    assert result["status"] != "PASS"


def _generator_for_code(manifest: dict, case: dict) -> CodingTaskGenerator:
    return CodingTaskGenerator(
        PROMPT_TASK,
        template_id=case["template_id"],
        difficulty=case["difficulty"],
        manifest_path=str(MANIFEST_PATH),
    )


# --- Фаза 1: Coverage по манифесту и версии ---------------------------------


def _coding_records(tmp_path, rows):
    raw = tmp_path / "raw"
    raw.mkdir(parents=True)
    (raw / "run.json").write_text(json.dumps(rows), encoding="utf-8")
    reporter = Reporter(raw)
    reporter.all_results = reporter._load_all_results()
    return reporter


def test_coverage_denominator_comes_from_manifest(tmp_path):
    """Coverage = покрытые пары / пары манифеста, а не число присутствующих записей."""
    rows = [
        {
            "model_name": "m1",
            "test_id": "t_coding",
            "is_correct": True,
            "score": 1.0,
            "verification_status": "PASS",
            "template_id": "cart",
            "difficulty": "L1",
            "test_family": "component",
            "manifest_id": "abc",
            "manifest_pairs": 10,
            "execution_time_ms": 100,
        }
    ]
    reporter = _coding_records(tmp_path, rows)
    tables = reporter._coding_metrics_tables()
    assert tables["matrix_pairs"] == 10
    assert float(tables["overall"].loc[0, "Coverage"]) == pytest.approx(0.1)


def test_metrics_do_not_mix_manifest_versions(tmp_path):
    base = {
        "test_id": "t_coding",
        "verification_status": "PASS",
        "template_id": "cart",
        "difficulty": "L1",
        "test_family": "component",
        "execution_time_ms": 100,
    }
    rows = [
        {**base, "model_name": "m1", "is_correct": True, "score": 1.0, "manifest_id": "new", "manifest_pairs": 10},
        {**base, "model_name": "m1", "is_correct": True, "score": 1.0, "manifest_id": "new", "manifest_pairs": 10},
        {**base, "model_name": "m1", "is_correct": False, "score": 0.0, "manifest_id": "old", "manifest_pairs": 10},
    ]
    reporter = _coding_records(tmp_path, rows)
    tables = reporter._coding_metrics_tables()
    assert int(tables["overall"].loc[0, "cases"]) == 2, "записи другого манифеста не должны входить"
    assert float(tables["overall"].loc[0, "mean_score"]) == pytest.approx(1.0)


# --- Фаза 1: осмысленность проверки состояния после перезапуска -------------


@pytest.mark.parametrize(
    "case",
    [case for case in load_manifest(MANIFEST_PATH)["cases"] if case["requires_persistence"]],
    ids=lambda case: case["case_id"],
)
def test_l3_restart_check_depends_on_persisted_state(case):
    """
    Второй запуск обязан отличаться от «свежего» состояния, иначе проверка
    персистентности ничего не доказывает.
    """
    spec, ops, _prompt = build_case_parts(
        case["seed"], case["template_id"], case["difficulty"], case["case_index"]
    )
    assert spec.requires_persistence
    chunk = (len(ops) + 1) // 2
    first, second = ops[:chunk], ops[chunk:]
    assert second, "второй батч не должен быть пустым"

    files = get_template(spec.template_id).reference_files(spec)
    continued_trace, error = ReferenceOracle(files).replay(ops)
    assert error is None
    fresh_trace, error = ReferenceOracle(files).replay(second)
    assert error is None

    continued = [continued_trace[op.op_id] for op in second]
    fresh = [fresh_trace[op.op_id] for op in second]
    assert continued != fresh, "состояние после перезапуска не влияет на результат"


# --- Фаза 2: эталон на всех 20 кейсах манифеста ------------------------------


def test_reference_passes_every_manifest_case(manifest):
    """PASS 20/20, Score 1.0, без INVALID_CASE."""
    generator = CodingTaskGenerator(PROMPT_TASK, manifest_path=str(MANIFEST_PATH))
    results = []
    for case in manifest["cases"]:
        generated = generator.generate()
        spec, ops, _prompt = build_case_parts(
            case["seed"], case["template_id"], case["difficulty"], case["case_index"]
        )
        result = generator.verify(_reference_answer(spec), generated["expected_output"])
        results.append((case["case_id"], case["template_id"], case["difficulty"], result))

    failures = [
        (case_id, template_id, difficulty, result["status"], result["score"])
        for case_id, template_id, difficulty, result in results
        if result["status"] != STATUS_PASS or float(result["score"]) != 1.0
    ]
    assert failures == [], f"эталон не прошёл: {failures[:5]}"
    assert all(result["status"] != "INVALID_CASE" for *_rest, result in results)
    assert len(results) == 20


def test_manifest_cases_cover_all_required_commands(manifest):
    for case in manifest["cases"]:
        spec, ops, _prompt = build_case_parts(
            case["seed"], case["template_id"], case["difficulty"], case["case_index"]
        )
        used = {op.args[0] for op in ops}
        missing = [command for command in spec.rules if command not in used]
        assert not missing, f"{case['case_id']}: нет операций для {missing}"
        assert set(spec.rules) == set(case["required_commands"])


@pytest.mark.parametrize(
    "template_id, difficulty",
    [("inventory", "L2"), ("scheduler", "L2"), ("booking", "L2")],
)
def test_prepared_defects_are_detected_on_manifest_cases(template_id, difficulty, manifest):
    """Подготовленные дефектные реализации не должны получать PASS."""
    case = next(
        c
        for c in manifest["cases"]
        if c["template_id"] == template_id and c["difficulty"] == difficulty
    )
    spec, _ops, _prompt = build_case_parts(
        case["seed"], case["template_id"], case["difficulty"], case["case_index"]
    )
    template = get_template(template_id)
    source = template.reference_files(spec)["solution.py"]

    mutations = {
        "inventory": (
            "        if item is None:\n            return \"error\"",
            "        if item is None:\n            return 0  # дефект: нет валидации",
        ),
        "scheduler": (
            "        if task_id in self.data[\"tasks\"]:\n            return \"error\"",
            "        if False:\n            return \"error\"  # дефект: дубликаты разрешены",
        ),
        "booking": (
            "        if self._conflicts(resource, start, end):\n            return \"error\"",
            "        if False:\n            return \"error\"  # дефект: пересечения разрешены",
        ),
    }
    old, new = mutations[template_id]
    broken = source.replace(old, new, 1)
    assert broken != source, f"{template_id}: мутация не применилась"

    generator = CodingTaskGenerator(
        PROMPT_TASK, template_id=template_id, difficulty=difficulty, manifest_path=str(MANIFEST_PATH)
    )
    generated = generator.generate()
    result = generator.verify(f"```python\n{broken}\n```", generated["expected_output"])
    assert result["status"] != STATUS_PASS, f"{template_id}: дефект не обнаружен"
    assert result["score"] < 1.0


# --- Фаза 1: границы правил в prompt совпадают с эталоном -------------------


def _replay(template_id: str, spec, ops):
    return ReferenceOracle(get_template(template_id).reference_files(spec)).replay(ops)


def test_scheduler_priority_range_matches_prompt():
    from baselogic.tests.plugins.coding.contracts import Operation

    spec, _ops, prompt = build_case_parts(PILOT_SEED, "scheduler", "L2", 4)
    max_priority = spec.entities["max_priority"]
    assert f"0..{max_priority}" in prompt
    trace, error = _replay(
        "scheduler",
        spec,
        [Operation(0, ("submit", "a", max_priority, 1)), Operation(1, ("submit", "b", max_priority + 1, 1))],
    )
    assert error is None
    assert trace[0] == 1
    assert trace[1] == "error"


def test_booking_initial_and_boundary_rules_match_prompt():
    from baselogic.tests.plugins.coding.contracts import Operation

    spec, _ops, prompt = build_case_parts(PILOT_SEED, "booking", "L1", 0)
    resource = spec.entities["resources"][0]
    assert "start < 0" in prompt and "end <= start" in prompt
    trace, error = _replay(
        "booking",
        spec,
        [
            Operation(0, ("book", resource, -1, 5, "u")),
            Operation(1, ("book", resource, 5, 5, "u")),
            Operation(2, ("schedule", resource)),
        ],
    )
    assert error is None
    assert trace[0] == "error" and trace[1] == "error"
    assert trace[2] == [], "начальное состояние календаря должно быть пустым"


def test_inventory_and_cart_boundaries_match_prompt():
    from baselogic.tests.plugins.coding.contracts import Operation

    spec, _ops, prompt = build_case_parts(PILOT_SEED, "inventory", "L1", 0)
    sku = spec.entities["skus"][0]
    assert "qty <= 0" in prompt and "unit_cost < 0" in prompt
    trace, error = _replay(
        "inventory",
        spec,
        [
            Operation(0, ("receive", sku, 0, 1.0)),
            Operation(1, ("receive", sku, 1, -0.5)),
            Operation(2, ("receive", sku, 1, 0.0)),
        ],
    )
    assert error is None
    assert trace[0] == "error" and trace[1] == "error" and trace[2] == 1

    cart_spec, _ops2, cart_prompt = build_case_parts(PILOT_SEED, "cart", "L1", 1)
    assert "0..50" in cart_prompt
    cart_trace, cart_error = _replay(
        "cart",
        cart_spec,
        [
            Operation(0, ("add", "a", 10.0, 1)),
            Operation(1, ("coupon", 50)),
            Operation(2, ("coupon", 51)),
        ],
    )
    assert cart_error is None
    assert cart_trace[1] == 50 and cart_trace[2] == "error"
