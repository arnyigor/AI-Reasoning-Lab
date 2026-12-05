"""
P0-регрессии: дефекты валидаторов, подтверждённые эмпирически.

Каждый тест фиксирует дефект, который давал ложный PASS (или ложный FAIL)
до исправления. Набор должен падать на старой версии плагинов.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from baselogic.core.plugin_manager import PluginManager
from baselogic.core.preflight import language_ready, tool_status
from baselogic.tests.plugins.custom_logic import CustomLogicTestGenerator
from baselogic.tests.plugins.t_advanced_reasoning_stress import AdvancedReasoningTestGenerator
from baselogic.tests.plugins.t_instructions_code import CodeTask, CombatCodeAgentTestGenerator
from baselogic.tests.plugins.t_multi_hop_context_advanced_ru import (
    RussianAdvancedMultiHopContextGenerator as MultiHopRuGenerator,
)


def _forgery_for(task: "CodeTask") -> str:
    """Пустой каркас, содержащий все обязательные подстроки — но не работающий."""
    if task.language == "python":
        body = "class Dummy:\n    pass\n"
        prefix = "# "
        fence = "```python\n"
    elif task.language in ("kotlin", "java"):
        body = "class Dummy\n"
        prefix = "// "
        fence = "```kotlin\n"
    else:
        body = "class Dummy {}\n"
        prefix = "// "
        fence = "```\n"
    return fence + body + "".join(f"{prefix}{c}\n" for c in task.expected_changes) + "```"


@pytest.fixture(autouse=True)
def allow_process_backend(monkeypatch):
    """
    Явный opt-in на процессный backend.

    Плагин исполняет код модели, а безопасный контейнерный backend в этом
    окружении недоступен (нет docker/podman). Без opt-in'а корректное решение
    получает INFRA_ERROR — это поведение проверяется отдельным тестом.
    """
    monkeypatch.setenv("BC_ALLOW_UNSAFE_EXECUTION", "1")


@pytest.fixture(scope="module")
def code_gen() -> CombatCodeAgentTestGenerator:
    return CombatCodeAgentTestGenerator("t_instructions_code")


# --- t_instructions_code: банк задач -----------------------------------------


def test_task_bank_has_no_tasks_without_execution(code_gen):
    assert code_gen.tasks, "банк задач не должен быть пустым"
    for task in code_gen.tasks:
        assert task.test_mode == "execute", f"{task.task_id}: нет исполняемого режима"
        assert task.test_code.strip(), f"{task.task_id}: пустой test_code"


def test_task_bank_has_no_logic_executed_through_substrings_only(code_gen):
    """Ложный PASS: пустой каркас с подстроками в комментариях."""
    leaked = []
    for task in code_gen.tasks:
        result = code_gen.verify(_forgery_for(task), {"task": task})
        if result.get("is_correct"):
            leaked.append(task.task_id)
    assert not leaked, f"Задачи проходят на пустом каркасе: {leaked}"


def test_bank_excludes_known_unverified_tasks(code_gen):
    ids = {t.task_id for t in code_gen.tasks}
    assert ids.isdisjoint(CombatCodeAgentTestGenerator.UNVERIFIED_TASK_IDS)


def test_task_without_executable_test_is_not_verified(code_gen):
    """Отсутствие исполняемого теста — не PASS, а NOT_VERIFIED."""
    task = CodeTask(
        task_id="synthetic_no_test",
        language="python",
        mode="feature_add",
        description="без проверки",
        original_code="",
        user_request="x",
        expected_changes=["foo"],
        test_code="",
        test_mode="structure_only",
    )
    result = code_gen.verify("```python\n# foo\n```", {"task": task})
    assert result["is_correct"] is False
    assert result["details"]["status"] == "NOT_VERIFIED"


# --- t_instructions_code: исполняемая проверка реально работает ----------------

_RACE_FIXED = '''```python
import asyncio
import time

class RateLimiter:
    def __init__(self, max_requests: int, window_seconds: float):
        self.max_requests = max_requests
        self.window = window_seconds
        self.requests = {}
        self.locks = {}
        self._guard = asyncio.Lock()

    async def _lock_for(self, client_id: str) -> asyncio.Lock:
        async with self._guard:
            if client_id not in self.locks:
                self.locks[client_id] = asyncio.Lock()
            return self.locks[client_id]

    async def is_allowed(self, client_id: str) -> bool:
        lock = await self._lock_for(client_id)
        async with lock:
            now = time.time()
            history = [w for w in self.requests.get(client_id, []) if now - w < self.window]
            if len(history) >= self.max_requests:
                self.requests[client_id] = history
                return False
            history.append(now)
            self.requests[client_id] = history
            return True
```'''

_RACE_BROKEN = '''```python
import time

class RateLimiter:
    def __init__(self, max_requests: int, window_seconds: float):
        self.max_requests = max_requests
        self.window = window_seconds
        self.requests = {}

    async def is_allowed(self, client_id: str) -> bool:
        now = time.time()
        history = [w for w in self.requests.get(client_id, []) if now - w < self.window]
        if len(history) >= self.max_requests:
            return False
        history.append(now)
        self.requests[client_id] = history
        return True
```'''


def test_executed_task_accepts_correct_solution(code_gen):
    task = next(t for t in code_gen.tasks if t.task_id == "python_fix_race_condition")
    result = code_gen.verify(_RACE_FIXED, {"task": task})
    assert result["is_correct"] is True, result.get("details")
    assert result["details"]["level"] == "full_success"


def test_executed_task_rejects_solution_without_lock(code_gen):
    task = next(t for t in code_gen.tasks if t.task_id == "python_fix_race_condition")
    result = code_gen.verify(_RACE_BROKEN, {"task": task})
    assert result["is_correct"] is False


# --- воспроизводимость -------------------------------------------------------


def test_same_seed_gives_same_task_sequence():
    a = [CombatCodeAgentTestGenerator("t", seed=42).generate()["prompt"] for _ in range(3)]
    b = [CombatCodeAgentTestGenerator("t", seed=42).generate()["prompt"] for _ in range(3)]
    assert a == b


def test_case_index_advances_within_generator():
    gen = CombatCodeAgentTestGenerator("t", seed=42)
    ids = [gen.generate()["expected_output"]["task"].task_id for _ in range(len(gen.tasks))]

    # за один полный цикл покрываются все задачи банка, без повторов
    assert sorted(ids) == sorted(t.task_id for t in gen.tasks)


def test_different_seed_gives_different_order():
    gen_a = CombatCodeAgentTestGenerator("t", seed=42)
    gen_b = CombatCodeAgentTestGenerator("t", seed=7)
    seq_a = [gen_a.generate()["expected_output"]["task"].task_id for _ in range(len(gen_a.tasks))]
    seq_b = [gen_b.generate()["expected_output"]["task"].task_id for _ in range(len(gen_b.tasks))]
    assert seq_a != seq_b


# --- строгая верификация ответов --------------------------------------------


@pytest.fixture(scope="module")
def adv_case():
    gen = AdvancedReasoningTestGenerator("t")
    case = gen.generate()
    return gen, case


def test_advanced_reasoning_accepts_exact_answer(adv_case):
    gen, case = adv_case
    assert gen.verify(case["expected_output"]["answer"], case["expected_output"])["is_correct"] is True


@pytest.mark.parametrize(
    "template",
    [
        "NOT {answer}",
        "возможно {answer}",
        "не уверен, но {answer}",
    ],
)
def test_advanced_reasoning_rejects_answer_inside_negation(adv_case, template):
    gen, case = adv_case
    answer = case["expected_output"]["answer"]
    result = gen.verify(template.format(answer=answer), case["expected_output"])
    assert result["is_correct"] is False, f"ложный PASS на '{template}'"


def test_multi_hop_ru_accepts_labelled_answer():
    gen = MultiHopRuGenerator("t")
    case = gen.generate()
    expected = case["expected_output"]
    text = expected if isinstance(expected, str) else gen._format_answer_string(expected)

    assert gen.verify(f"Ответ: {text}", expected)["is_correct"] is True
    assert gen.verify(text.replace(";", "; "), expected)["is_correct"] is True


def test_multi_hop_ru_rejects_negated_answer():
    gen = MultiHopRuGenerator("t")
    case = gen.generate()
    expected = case["expected_output"]
    text = expected if isinstance(expected, str) else gen._format_answer_string(expected)

    assert gen.verify(f"NOT {text}", expected)["is_correct"] is False
    assert gen.verify(f"{text} — впрочем, это неверно", expected)["is_correct"] is False


# --- custom_logic: корректно поставленная задача -----------------------------


@pytest.fixture(scope="module")
def logic_gen():
    gen = CustomLogicTestGenerator("custom_logic")
    return gen, gen.generate()


def test_logic_task_is_well_posed(logic_gen):
    _gen, case = logic_gen
    assert "190 miles" in case["prompt"], "в условии должно быть расстояние между станциями"
    assert "10:00 AM" in case["expected_output"]


def test_logic_accepts_correct_json(logic_gen):
    gen, case = logic_gen
    assert gen.verify('{"meeting_time": "10:00 AM"}', case["expected_output"])["is_correct"] is True


@pytest.mark.parametrize(
    "answer",
    [
        "Недостаточно данных: расстояние не задано.",
        "10:00 AM",
        '{"meeting_time": "1:00 PM"}',
        '{"meeting_time": "10:00 AM, 1:00 PM"}',
        '{"meeting_time": "13:00"}',
    ],
)
def test_logic_rejects_bad_answers(logic_gen, answer):
    gen, case = logic_gen
    assert gen.verify(answer, case["expected_output"])["is_correct"] is False


# --- эталон в test_config.json ----------------------------------------------


def test_kotlin_substring_reference_matches_math():
    config_path = Path("baselogic/tests/plugins/test_config.json")
    config = json.loads(config_path.read_text(encoding="utf-8"))
    text = config["execution"]["input_args"][0]
    expected = config["execution"]["expected_output"]

    distinct = len(set(text))
    correct = distinct * (distinct + 1) // 2 + 1  # + пустая подстрока
    assert expected == correct, f"{text}: ожидалось {correct}, в конфиге {expected}"


# --- отключённые плагины и preflight ----------------------------------------


def test_false_pass_plugin_is_not_discovered():
    plugins = PluginManager().discover_plugins()
    assert "t_complex_code_problem" not in plugins


def test_preflight_reports_known_languages():
    status = tool_status()
    assert set(status) == {"python", "javascript", "typescript", "java", "kotlin"}
    assert language_ready("python") is True
