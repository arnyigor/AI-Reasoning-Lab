"""
P2.1: шаблоны Coding Generator, качество проверок и обнаружение дефектов.

Проверяется:

* эталон каждого шаблона и уровня даёт ровно 1.0;
* детерминизм (seed + индекс кейса + шаблон + уровень) и влияние seed на
  спецификацию, а не только на скрытые данные;
* покрытие требований: каждая команда спецификации встречается в сценарии,
  граничные операции присутствуют, многофайловость и персистентность на L3;
* обнаружение намеренно дефектных реализаций (мутации эталона по одной правке);
* независимые контрольные примеры, посчитанные вручную;
* INVALID_CASE при неработающем эталоне.
"""

from __future__ import annotations

import random

import pytest

from baselogic.tests.plugins.coding.contracts import (
    DIFFICULTIES,
    Operation,
    ReferenceOracle,
    files_from_answer,
)
from baselogic.tests.plugins.coding.templates import (
    MATRIX,
    TEMPLATES,
    get_template,
)
from baselogic.tests.plugins.t_coding import (
    CodingTaskGenerator,
    _spec_from_dict,
)

PROMPT_TASK = "t_coding"


@pytest.fixture(autouse=True)
def allow_process_backend(monkeypatch):
    """Нативный backend: основное окружение разработки на Windows."""
    monkeypatch.setenv("BC_ALLOW_UNSAFE_EXECUTION", "1")


def _case(template_id: str, difficulty: str, seed: int = 3):
    gen = CodingTaskGenerator(
        PROMPT_TASK, seed=seed, template_id=template_id, difficulty=difficulty
    )
    case = gen.generate()
    spec = _spec_from_dict(case["expected_output"]["spec"])
    return gen, case, spec


def _answer(template, spec) -> str:
    files = template.reference_files(spec)
    if spec.requires_multi_file:
        return "".join(f"# === FILE: {name} ===\n{body}\n" for name, body in files.items())
    return files["solution.py"]


@pytest.mark.parametrize("template_id, difficulty", MATRIX)
def test_reference_implementation_scores_one(template_id, difficulty):
    gen, case, spec = _case(template_id, difficulty)
    template = get_template(template_id)
    result = gen.verify(_answer(template, spec), case["expected_output"])
    assert result["status"] == "PASS", result["details"]
    assert result["score"] == 1.0
    assert result["details"]["mismatches"] == []


@pytest.mark.parametrize("template_id, difficulty", MATRIX)
def test_every_rule_is_covered_by_the_scenario(template_id, difficulty):
    _, case, spec = _case(template_id, difficulty)
    commands = {op["args"][0] for op in case["expected_output"]["ops"]}
    missing = [rule for rule in spec.rules if rule not in commands]
    assert not missing, f"нет операций для правил: {missing}"
    edges = [op for op in case["expected_output"]["ops"] if op.get("kind") == "edge"]
    assert edges, "сценарий не содержит обязательных граничных операций"


@pytest.mark.parametrize("template_id, difficulty", MATRIX)
def test_case_generation_is_deterministic(template_id, difficulty):
    first = CodingTaskGenerator(PROMPT_TASK, seed=7, template_id=template_id, difficulty=difficulty)
    second = CodingTaskGenerator(PROMPT_TASK, seed=7, template_id=template_id, difficulty=difficulty)
    case_a = first.generate()["expected_output"]
    case_b = second.generate()["expected_output"]
    assert case_a["spec_fingerprint"] == case_b["spec_fingerprint"]
    assert case_a["ops"] == case_b["ops"]
    assert first.__class__(PROMPT_TASK, seed=7, template_id=template_id, difficulty=difficulty).generate()[
        "prompt"
    ] == first.__class__(PROMPT_TASK, seed=7, template_id=template_id, difficulty=difficulty).generate()[
        "prompt"
    ]


@pytest.mark.parametrize("template_id", sorted(TEMPLATES))
def test_seed_changes_the_specification_not_only_the_data(template_id):
    template = get_template(template_id)
    difficulty = "L1"
    fingerprints = set()
    for seed in range(1, 9):
        _, _, spec = _case(template_id, difficulty, seed=seed)
        fingerprints.add(repr(sorted(spec.entities.items())))
    assert len(fingerprints) > 1, f"{template_id}: seed не влияет на спецификацию"


def test_l3_requires_multi_file_answer():
    gen, case, spec = _case("inventory", "L3")
    template = get_template("inventory")
    single_file = template.reference_files(spec)["solution.py"]
    result = gen.verify(single_file, case["expected_output"])
    assert result["status"] == "FAIL"
    assert "многофайлов" in result["details"]["reason"]


def test_l3_without_persistence_is_detected():
    gen, case, spec = _case("booking", "L3")
    template = get_template("booking")
    files = dict(template.reference_files(spec))
    files["solution.py"] = files["solution.py"].replace("_SAVE(self.data)", "None")
    answer = "".join(f"# === FILE: {name} ===\n{body}\n" for name, body in files.items())
    result = gen.verify(answer, case["expected_output"])
    assert result["status"] != "PASS", result["details"]
    assert result["score"] < 1.0


def test_broken_oracle_is_invalid_case(monkeypatch):
    gen, case, spec = _case("cart", "L1")
    template = get_template("cart")
    broken = dict(template.reference_files(spec))
    broken["solution.py"] = "raise RuntimeError('эталон сломан')\n"
    monkeypatch.setattr(template, "reference_files", lambda spec: broken)
    result = gen.verify("def solve(command, *args):\n    return 0\n", case["expected_output"])
    assert result["status"] == "INVALID_CASE"
    assert "эталон" in result["details"]["reason"]


# --- намеренно дефектные реализации -----------------------------------------


def _mutate_reference(template_id: str, difficulty: str, old: str, new: str) -> str:
    _, _, spec = _case(template_id, difficulty)
    template = get_template(template_id)
    files = dict(template.reference_files(spec))
    assert old in files["solution.py"], f"мутация не применима: {old!r}"
    files["solution.py"] = files["solution.py"].replace(old, new, 1)
    if spec.requires_multi_file:
        return "".join(f"# === FILE: {name} ===\n{body}\n" for name, body in files.items())
    return files["solution.py"]


DEFECTS = [
    # (шаблон, уровень, что сломано, строка-до, строка-после)
    (
        "cart",
        "L1",
        "отсутствие валидации аргументов",
        "if qty <= 0 or price < 0:",
        "if qty <= -1000 or price < 0:",
    ),
    (
        "cart",
        "L1",
        "игнорирование скидки",
        "discount = _round(subtotal * self.data[\"discount\"] / 100)",
        "discount = 0.0",
    ),
    (
        "inventory",
        "L1",
        "игнорирование бизнес-правила нехватки",
        'if _POLICY == "error" and self._available(sku) < qty:',
        "if False:",
    ),
    (
        "inventory",
        "L2",
        "отсутствие учёта резерва в остатке",
        'item["reserved"] += qty',
        'item["reserved"] += 0',
    ),
    (
        "scheduler",
        "L1",
        "run_next не убирает задачу из очереди",
        'del self.data["tasks"][best]',
        "None",
    ),
    (
        "scheduler",
        "L2",
        "повторный submit принимается",
        'if task_id in self.data["tasks"]:',
        "if False:",
    ),
    (
        "booking",
        "L1",
        "нет проверки пересечения броней",
        "if self._conflicts(resource, start, end):",
        "if False:",
    ),
    (
        "booking",
        "L2",
        "extend не проверяет пересечение",
        "if self._conflicts(booking[\"resource\"], booking[\"start\"], new_end, ignore=str(booking_id)):",
        "if False:",
    ),
]


@pytest.mark.parametrize("template_id, difficulty, title, old, new", DEFECTS)
def test_defective_implementation_is_detected(template_id, difficulty, title, old, new):
    gen, case, spec = _case(template_id, difficulty)
    answer = _mutate_reference(template_id, difficulty, old, new)
    result = gen.verify(answer, case["expected_output"])
    assert result["status"] != "PASS", f"{title}: дефект не обнаружен ({result['status']})"
    assert result["score"] < 1.0


def test_empty_implementation_scores_zero():
    gen, case, _ = _case("inventory", "L1")
    result = gen.verify("def solve(command, *args):\n    return None\n", case["expected_output"])
    assert result["status"] == "FAIL"
    assert result["score"] == 0.0


def test_hardcoded_answers_are_detected():
    gen, case, spec = _case("booking", "L1")
    hardcoded = (
        "def solve(command, *args):\n"
        "    if command == 'book':\n"
        "        return 1\n"
        "    if command == 'cancel':\n"
        "        return 1\n"
        "    return []\n"
    )
    result = gen.verify(hardcoded, case["expected_output"])
    assert result["status"] != "PASS"
    assert result["score"] < 1.0


def test_state_is_not_shared_between_calls_of_different_cases():
    gen, first_case, spec = _case("scheduler", "L1")
    template = get_template("scheduler")
    answer = _answer(template, spec)
    assert gen.verify(answer, first_case["expected_output"])["status"] == "PASS"
    second_case = gen.generate()
    assert second_case["expected_output"]["spec_fingerprint"] != first_case["expected_output"][
        "spec_fingerprint"
    ]


# --- независимые контрольные примеры ---------------------------------------


def _replay(template_id: str, difficulty: str, seed: int, ops):
    _, _, spec = _case(template_id, difficulty, seed=seed)
    template = get_template(template_id)
    oracle = ReferenceOracle(template.reference_files(spec))
    trace, error = oracle.replay(ops)
    assert error is None, error
    return spec, trace


def test_reference_cart_matches_hand_computed_values():
    ops = [
        Operation(0, ("add", "apple", 10.0, 2)),
        Operation(1, ("total",)),
        Operation(2, ("coupon", 10)),
        Operation(3, ("checkout",)),
        Operation(4, ("total",)),
    ]
    _, trace = _replay("cart", "L1", 3, ops)
    assert trace[0] == 2
    assert trace[1] == 20.0
    assert trace[2] == 10
    assert trace[3] == {"subtotal": 20.0, "discount": 2.0, "total": 18.0, "items": 2}
    assert trace[4] == 0.0


def test_reference_inventory_matches_hand_computed_values():
    ops = [
        Operation(0, ("receive", "bolt", 10, 2.5)),
        Operation(1, ("stock", "bolt")),
        Operation(2, ("reserve", "bolt", 4)),
        Operation(3, ("stock", "bolt")),
        Operation(4, ("issue", "bolt", 5)),
        Operation(5, ("value",)),
        Operation(6, ("release", "bolt", 10)),
    ]
    _, trace = _replay("inventory", "L1", 3, ops)
    assert trace[0] == 10
    assert trace[1] == 10
    assert trace[2] == 4
    assert trace[3] == 6
    assert trace[4] == 1  # qty 5, reserved 4 -> доступно 1
    assert trace[5] == 2.5  # 1 * 2.5
    assert trace[6] == "error"  # release больше резерва


def test_reference_scheduler_matches_hand_computed_values():
    ops = [
        Operation(0, ("submit", "alpha", 1, 10)),
        Operation(1, ("submit", "beta", 1, 5)),
        Operation(2, ("submit", "beta", 2, 3)),  # дубликат, ещё в очереди
        Operation(3, ("run_next",)),
        Operation(4, ("pending",)),
        Operation(5, ("submit", "alpha", 2, 7)),  # после выполнения не дубликат
        Operation(6, ("run_next",)),
        Operation(7, ("pending",)),
        Operation(8, ("estimate",)),
    ]
    spec, trace = _replay("scheduler", "L2", 3, ops)
    # при равном приоритете обе политики выбирают "alpha"
    assert trace[2] == "error"
    assert trace[3] == "alpha"
    assert trace[4] == ["beta"]
    assert trace[5] == 2
    assert trace[6] == "alpha"  # приоритет 2 выше приоритета beta (1)
    assert trace[7] == ["beta"]
    assert trace[8] == 5  # стоимость beta


def test_reference_booking_matches_hand_computed_values():
    ops = [
        Operation(0, ("book", "room-a", 10, 20, "ivanov")),
        Operation(1, ("book", "room-a", 20, 25, "petrov")),
        Operation(2, ("book", "room-a", 19, 22, "sidorov")),
        Operation(3, ("schedule", "room-a")),
    ]
    spec, trace = _replay("booking", "L1", 3, ops)
    if spec.entities["overlap"] == "half_open":
        assert trace[0] == 1
        assert trace[1] == 2
        assert trace[2] == "error"
        assert trace[3] == [[10, 20, "ivanov"], [20, 25, "petrov"]]
    else:
        assert trace[0] == 1
        assert trace[1] == "error"  # 20 == 20 считается пересечением
        assert trace[2] == "error"
        assert trace[3] == [[10, 20, "ivanov"]]


def test_files_from_answer_requires_markers_for_multi_file():
    _, _, spec = _case("inventory", "L3")
    assert files_from_answer("def solve(command, *args):\n    return 0\n", spec) is None
    files = files_from_answer(
        "# === FILE: solution.py ===\ndef solve(command, *args):\n    return 0\n"
        "# === FILE: state_io.py ===\ndef load_state(d):\n    return d\n",
        spec,
    )
    assert files is not None and set(files) == {"solution.py", "state_io.py"}


def test_t_coding_fails_closed_without_execution_mode(monkeypatch):
    monkeypatch.delenv("BC_ALLOW_UNSAFE_EXECUTION", raising=False)
    gen, case, spec = _case("cart", "L1")
    template = get_template("cart")
    result = gen.verify(_answer(template, spec), case["expected_output"])
    assert result["status"] == "INFRA_ERROR"
    assert result["details"]["execution_status"] == "ISOLATION_UNAVAILABLE"


def test_unknown_family_and_template_are_rejected():
    with pytest.raises(ValueError):
        CodingTaskGenerator(PROMPT_TASK, family="nonexistent")
    with pytest.raises(Exception):
        CodingTaskGenerator(PROMPT_TASK, template_id="nonexistent")


def test_case_index_changes_the_case():
    gen = CodingTaskGenerator(PROMPT_TASK, seed=11)
    first = gen.generate()["expected_output"]
    second = gen.generate()["expected_output"]
    assert (first["template_id"], first["difficulty"]) != (
        second["template_id"],
        second["difficulty"],
    ) or first["spec_fingerprint"] != second["spec_fingerprint"]


def test_plan_covers_the_full_matrix():
    gen = CodingTaskGenerator(PROMPT_TASK, seed=1)
    seen = {(plan[0], plan[1]) for plan in gen.plan}
    assert seen == set(MATRIX)
    assert {level for _, level in MATRIX} == {"L1", "L2", "L3"}
