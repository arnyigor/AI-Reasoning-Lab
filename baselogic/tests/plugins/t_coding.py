"""
Единый генератор задач категории «программирование» (P2, первый срез).

Публичный генератор один — `CodingTaskGenerator`. Внутри — семейства задач;
сейчас реализовано и проверено только ``application`` (генеративный Application
Benchmark). Остальные семейства из плана (Algorithm, Component, Repository Edit,
Bug Fix, Refactoring, Concurrency, Test Generation) ещё не реализованы и не
выдаются за готовые.

Как устроен Application Benchmark:

* сценарий (последовательность операций над состоянием) генерируется
  детерминированно из seed и индекса кейса;
* эталонная реализация живёт на хосте и не покидает его;
* проверка идёт через внешний доверенный валидатор (``validated_execution``):
  исполняемая среда получает только операции, сравнение и score считаются на
  хосте. Модель не может ни увидеть ожидаемые значения, ни подделать вердикт.
"""

from __future__ import annotations

import logging
import random
import re
from typing import Any, Dict, List, Optional

from baselogic.core.generated_case import (
    CASE_SCHEMA_VERSION,
    STATUS_INFRA_ERROR,
    GeneratedCase,
    VerificationResult,
)
from baselogic.core.validated_execution import run_validated_python
from baselogic.tests.abstract_test_generator import AbstractTestGenerator

log = logging.getLogger(__name__)

GENERATOR_VERSION = "0.1.0"
FUNCTION_NAME = "solve"

# Эталонная реализация — единственный источник истины: этот же текст
# используется как эталон на хосте и как «правильный ответ» в тестах.
REFERENCE_SOURCE = '''
class _Cart:
    def __init__(self):
        self.items = {}
        self.discount_percent = 0

    def _line_total(self, sku):
        item = self.items.get(sku)
        return 0.0 if item is None else round(item["price"] * item["qty"], 2)

    def add(self, sku, price, qty):
        price = float(price)
        qty = int(qty)
        if qty <= 0 or price < 0:
            return "error"
        current = self.items.get(sku)
        if current is None:
            self.items[sku] = {"price": price, "qty": qty}
        else:
            current["price"] = price
            current["qty"] += qty
        return self.items[sku]["qty"]

    def remove(self, sku, qty):
        qty = int(qty)
        if qty <= 0:
            return "error"
        current = self.items.get(sku)
        if current is None:
            return "error"
        current["qty"] = max(0, current["qty"] - qty)
        remaining = current["qty"]
        if remaining == 0:
            del self.items[sku]
        return remaining

    def total(self):
        return round(sum(self._line_total(sku) for sku in self.items), 2)

    def coupon(self, percent):
        percent = int(percent)
        if percent < 0 or percent > 50:
            return "error"
        self.discount_percent = percent
        return self.discount_percent

    def checkout(self):
        subtotal = self.total()
        discount = round(subtotal * self.discount_percent / 100, 2)
        result = {
            "subtotal": subtotal,
            "discount": discount,
            "total": round(subtotal - discount, 2),
            "items": sum(item["qty"] for item in self.items.values()),
        }
        self.items = {}
        self.discount_percent = 0
        return result


_cart = _Cart()


def solve(command, *args):
    handler = getattr(_cart, command, None)
    if handler is None:
        return "error"
    return handler(*args)
'''

COMMANDS = {
    "add": "add(sku, price, qty) -> новое количество sku; при повторе цена заменяется, количество складывается; qty <= 0 или price < 0 -> 'error'",
    "remove": "remove(sku, qty) -> оставшееся количество; отсутствующий sku или qty <= 0 -> 'error'; при нуле товар удаляется",
    "total": "total() -> сумма price*qty по корзине (round до 2 знаков)",
    "coupon": "coupon(percent) -> текущая скидка; допустимо 0..50, иначе 'error'",
    "checkout": "checkout() -> {'subtotal','discount','total','items'}, затем очистка корзины и скидки",
}

_PROMPT_TEMPLATE = """\
Реализуй сервис корзины интернет-магазина на Python.

Интерфейс (ровно один модуль, без внешних зависимостей):

```python
def solve(command, *args):
    ...
```

Команды и точная семантика:

{commands}

Правила:
- состояние хранится в модуле между вызовами solve (каждый кейс — новый процесс);
- КАЖДАЯ команда возвращает значение (нет «void»-команд): неверные аргументы
  возвращают строку "error", а не исключение;
- деньги округляются до 2 знаков (round(x, 2));
- ответ — только блок кода Python, без объяснений.

Пример: add('a', 10.0, 2) -> 2, total() -> 20.0, coupon(10) -> 10,
checkout() -> {{'subtotal': 20.0, 'discount': 2.0, 'total': 18.0, 'items': 2}}.
"""


def _build_oracle() -> Dict[str, Any]:
    """Загружает эталонную реализацию в изолированное пространство имён (хост-сторона)."""
    namespace: Dict[str, Any] = {}
    exec(compile(REFERENCE_SOURCE, "<reference>", "exec"), namespace)  # noqa: S102 — наш собственный код
    return namespace


_ORACLE_NAMESPACE = _build_oracle()


def _generate_ops(rng: random.Random, size: int = 12) -> List[Dict[str, Any]]:
    skus = ["apple", "pear", "melon", "kiwi"]
    ops: List[Dict[str, Any]] = []
    for index in range(size):
        choice = rng.random()
        if choice < 0.45:
            ops.append(
                {
                    "op_id": index,
                    "args": [
                        "add",
                        rng.choice(skus),
                        round(rng.uniform(1, 50), 2),
                        rng.randint(1, 4),
                    ],
                }
            )
        elif choice < 0.62:
            ops.append(
                {"op_id": index, "args": ["remove", rng.choice(skus), rng.randint(-1, 3)]}
            )
        elif choice < 0.72:
            ops.append({"op_id": index, "args": ["coupon", rng.choice([0, 5, 10, 25, 60, -5])]})
        elif choice < 0.86:
            ops.append({"op_id": index, "args": ["total"]})
        elif choice < 0.96:
            ops.append({"op_id": index, "args": ["checkout"]})
        else:
            ops.append({"op_id": index, "args": ["unknown_command"]})
    if not any(op["args"][0] == "checkout" for op in ops):
        ops[-1] = {"op_id": len(ops) - 1, "args": ["checkout"]}
    return ops


class _ReplayOracle:
    """Эталон: воспроизводит сценарий и знает ожидаемый результат каждого шага."""

    def __init__(self) -> None:
        self._reset()

    def _reset(self) -> None:
        self._namespace = _build_oracle()
        self._solve = self._namespace["solve"]
        self._cache: Dict[int, Any] = {}

    def replay(self, ops: List[Dict[str, Any]]) -> Dict[int, Any]:
        self._reset()
        for op in ops:
            args = list(op.get("args") or [])
            try:
                self._cache[op["op_id"]] = self._solve(*args) if args else "error"
            except Exception as exc:  # эталон не должен падать; фиксируем как данные
                self._cache[op["op_id"]] = f"oracle error: {type(exc).__name__}: {exc}"
        return self._cache


_CODE_FENCE_RE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)


def _extract_python_code(llm_output: str) -> str:
    if not llm_output:
        return ""
    cleaned = self_cleanup(llm_output)
    matches = _CODE_FENCE_RE.findall(cleaned)
    if matches:
        return max(matches, key=len).strip()
    if "def solve(" in cleaned:
        return cleaned.strip()
    return ""


def self_cleanup(text: str) -> str:
    """Убирает think-блоки и markdown-обёртки (без зависимости от инстанса)."""
    cleaned = re.sub(r"<think\b[^>]*>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r"<thinking\b[^>]*>.*?</thinking>", "", cleaned, flags=re.DOTALL | re.IGNORECASE)
    return cleaned


class CodingTaskGenerator(AbstractTestGenerator):
    """
    Один публичный генератор для категории «программирование».

    Реализованное семейство: ``application`` (генеративный Application Benchmark
    с эталонной реализацией и автоматически генерируемыми операциями-проверками).
    """

    IMPLEMENTED_FAMILIES = ("application",)

    def __init__(self, test_id: str = "t_coding", seed: Optional[int] = None, family: str = "application"):
        super().__init__(test_id, seed=seed)
        if family not in self.IMPLEMENTED_FAMILIES:
            raise ValueError(
                f"семейство {family!r} ещё не реализовано; доступно: {self.IMPLEMENTED_FAMILIES}"
            )
        self.family = family

    def generate(self) -> Dict[str, Any]:
        case_index = self._case_index
        self._case_index += 1
        seed_case = GeneratedCase.create(
            task_id=f"{self.test_id}_{self.family}",
            generator_version=GENERATOR_VERSION,
            base_seed=self.seed,
            case_index=case_index,
            language="python",
            prompt="",
            expected={},
            metadata={"family": self.family},
        )
        rng = random.Random(seed_case.seed)
        ops = _generate_ops(rng)
        case = GeneratedCase.create(
            task_id=f"{self.test_id}_{self.family}",
            generator_version=GENERATOR_VERSION,
            base_seed=self.seed,
            case_index=case_index,
            language="python",
            prompt=self._build_prompt(),
            expected={"ops": ops},
            metadata={"family": self.family, "schema_version": CASE_SCHEMA_VERSION},
        )
        return {
            "prompt": case.prompt,
            "expected_output": {"case": case.to_dict(), "ops": ops},
        }

    def _build_prompt(self) -> str:
        commands = "\n".join(f"- {text}" for text in COMMANDS.values())
        return _PROMPT_TEMPLATE.format(commands=commands)

    def verify(self, llm_output: str, expected_output: Any) -> Dict[str, Any]:
        payload = expected_output or {}
        ops = payload.get("ops") or []
        case_meta = (payload.get("case") or {}).get("metadata", {})

        code = _extract_python_code(llm_output)
        if not code:
            return VerificationResult.failed(
                "код не найден в ответе",
                diagnostics={
                    "validator": "jsonl_reference",
                    "family": case_meta.get("family"),
                    "raw_preview": (llm_output or "")[:300],
                },
            ).to_verify_dict()

        oracle = _ReplayOracle()
        expected = oracle.replay(ops)

        # Валидатору нужен эталон по одной операции: берём предвычисленный шаг.
        report = run_validated_python(
            code,
            ops,
            lambda op: expected[op["op_id"]],
            func_name=FUNCTION_NAME,
        )
        result = VerificationResult(
            status=report.status if report.status != STATUS_INFRA_ERROR else STATUS_INFRA_ERROR,
            score=report.score,
            checks=[
                {"check": "ops_total", "value": report.total},
                {"check": "ops_passed", "value": report.passed},
            ],
            diagnostics={
                "validator": "jsonl_reference",
                "family": case_meta.get("family"),
                "case_id": (payload.get("case") or {}).get("case_id"),
                "mismatches": report.mismatches[:10],
                "execution_status": report.execution.get("status"),
                "execution_backend": report.execution.get("backend"),
                "isolation_level": report.execution.get("isolation"),
                "unsafe_execution": bool(report.execution.get("unsafe", False)),
                "stderr_preview": str(report.execution.get("stderr", ""))[:500],
            },
        )
        return result.to_verify_dict()
