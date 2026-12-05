"""
Контракты Coding Generator.

Минимальный набор, который реально используется генератором:

* ``ProblemSpecification`` — формальная спецификация задачи (правила, уровни,
  требования к файлам и персистентности); от неё строятся prompt, эталон и
  проверки.
* ``ProblemTemplate`` — шаблон семейства: строит спецификацию по seed и уровню,
  даёт независимый эталонный исходник и сценарий операций.
* ``PromptBuilder`` — текст задания из спецификации.
* ``ReferenceOracle`` — исполняет эталон в отдельном каталоге на хосте и
  воспроизводит сценарий (ожидаемые значения не покидают хост).
* ``ScoringPolicy`` — взвешивание операций и итоговый статус.
* ``Operation`` / ``Invariant`` — операция сценария и проверка эталонного следа.
"""

from __future__ import annotations

import importlib
import json
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from baselogic.core.generated_case import (
    STATUS_FAIL,
    STATUS_INVALID_CASE,
    STATUS_PARTIAL,
    STATUS_PASS,
)

#: Уровни сложности: правила, объём сценария и требования к реализации.
DIFFICULTIES = ("L1", "L2", "L3")

#: Версия политики оценки: меняет веса и правила статуса, поэтому входит в манифест.
SCORING_POLICY_VERSION = "1.0.0"


@dataclass(frozen=True)
class ProblemSpecification:
    """Формальная спецификация одной задачи."""

    template_id: str
    template_version: str
    family: str
    difficulty: str
    title: str
    interface: str
    rules: Mapping[str, str]
    edge_rules: Tuple[str, ...]
    entities: Mapping[str, Any]
    requires_multi_file: bool = False
    requires_persistence: bool = False
    state_file: str = "state.json"
    func_name: str = "solve"

    def fingerprint(self) -> Dict[str, Any]:
        """Подпись спецификации: по ней кейс воспроизводится однозначно."""
        return {
            "template_id": self.template_id,
            "template_version": self.template_version,
            "family": self.family,
            "difficulty": self.difficulty,
            "entities": dict(self.entities),
        }


@dataclass(frozen=True)
class Operation:
    """Операция сценария. ``kind`` участвует в весах оценки."""

    op_id: int
    args: Tuple[Any, ...]
    kind: str = "random"  # edge | random | invariant

    def to_payload(self) -> Dict[str, Any]:
        return {"op_id": self.op_id, "args": list(self.args), "kind": self.kind}


@dataclass(frozen=True)
class Invariant:
    """Проверка эталонного следа. Ошибка означает, что плох эталон, а не модель."""

    name: str
    check: Callable[[Mapping[int, Any], Sequence[Operation], ProblemSpecification], Optional[str]]


class PromptBuilder:
    """Собирает текст задания из спецификации."""

    def build(self, spec: ProblemSpecification) -> str:
        interface_header = (
            "Интерфейс (многофайловое решение, без внешних зависимостей):"
            if spec.requires_multi_file
            else "Интерфейс (ровно один модуль, без внешних зависимостей):"
        )
        lines: List[str] = [
            f"Задача: {spec.title}",
            "",
            f"Уровень сложности: {spec.difficulty}",
            "",
            interface_header,
            "",
            "```python",
            spec.interface,
            "```",
            "",
            "Команды и точная семантика:",
            "",
        ]
        for name, rule in spec.rules.items():
            lines.append(f"- {rule}")
        lines.extend(
            [
                "",
                "Правила:",
                "- КАЖДАЯ команда возвращает значение; неверные аргументы возвращают",
                '  строку "error", а не исключение;',
                "- начальное состояние пустое (нет товаров, задач, броней, порогов);",
                "- состояние живёт между вызовами solve внутри одного процесса;",
                "- типы сравниваются строго: int и float не взаимозаменяемы (2 != 2.0),",
                "  True != 1; возвращайте ровно те типы, что указаны в семантике;",
                "- ответ — только код, без объяснений.",
            ]
        )
        if spec.requires_multi_file:
            lines.extend(
                [
                    "",
                    "Многофайловое решение: раздели код минимум на два файла.",
                    "Формат ответа — блоки с маркерами:",
                    "",
                    "```",
                    "# === FILE: solution.py ===",
                    "...",
                    "# === FILE: state_io.py ===",
                    "...",
                    "```",
                    "",
                    f"`solution.py` обязан экспортировать функцию `{spec.func_name}`.",
                ]
            )
        if spec.requires_persistence:
            lines.extend(
                [
                    "",
                    f"Персистентность: состояние сохраняется в `{spec.state_file}` после",
                    "каждой изменяющей команды и восстанавливается при импорте модуля.",
                    "Тот же сценарий исполняется двумя отдельными запусками: второй",
                    "запуск обязан продолжить состояние первого.",
                ]
            )
        lines.extend(["", "Граничные случаи, которые проверяются обязательно:"])
        lines.extend(f"- {rule}" for rule in spec.edge_rules)
        return "\n".join(lines)


class ReferenceOracle:
    """
    Эталон: исходники шаблона материализуются в отдельном каталоге и импортируются.

    Материализация (а не exec строки) нужна, потому что многофайловые эталоны
    используют обычные импорты между своими файлами.
    """

    def __init__(self, files: Mapping[str, str], module: str = "solution", func_name: str = "solve"):
        self._files = dict(files)
        self._module = module
        self._func_name = func_name
        self._solve: Optional[Callable[..., Any]] = None

    def _materialize(self, workdir: str) -> Callable[..., Any]:
        for name, content in self._files.items():
            path = Path(workdir) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        sys.path.insert(0, workdir)
        for name in [name for name in sys.modules if name in (self._module, "state_io")]:
            del sys.modules[name]
        module = importlib.import_module(self._module)
        if sys.path and sys.path[0] == workdir:
            sys.path.pop(0)
        func = getattr(module, self._func_name, None)
        if func is None:
            raise RuntimeError(f"эталон не экспортирует {self._func_name}")
        return func

    def replay(self, ops: Sequence[Operation]) -> Tuple[Dict[int, Any], Optional[str]]:
        """
        Возвращает результаты эталона и (опционально) сообщение об ошибке эталона.

        Каталог эталона делается текущим на время replay: относительный
        ``state.json`` персистентных шаблонов не должен попадать в репозиторий.
        """
        workdir = tempfile.mkdtemp(prefix="bc-oracle-")
        previous_cwd = os.getcwd()
        try:
            # cwd меняется ДО импорта: персистентные эталоны читают state.json
            # при импорте модуля, и он должен оказаться в каталоге эталона.
            os.chdir(workdir)
            solve = self._materialize(workdir)
            trace: Dict[int, Any] = {}
            for op in ops:
                trace[op.op_id] = solve(*op.args)
            return trace, None
        except Exception as exc:  # noqa: BLE001 — любая ошибка эталона означает плохой кейс
            return {}, f"{type(exc).__name__}: {exc}"
        finally:
            os.chdir(previous_cwd)
            shutil.rmtree(workdir, ignore_errors=True)


@dataclass(frozen=True)
class ScoringPolicy:
    """
    Взвешивание операций.

    Граничные операции (``edge``) весят больше случайных: без них задание
    считается недоделанным даже при высоком проценте совпадений.
    """

    edge_weight: float = 2.0
    random_weight: float = 1.0

    def compute(
        self,
        ops: Sequence[Operation],
        failed_op_ids: Sequence[int],
        execution_status: str,
        execution_ok: bool,
    ) -> Tuple[str, float]:
        failed = set(failed_op_ids)
        total_weight = 0.0
        passed_weight = 0.0
        for op in ops:
            weight = self.edge_weight if op.kind == "edge" else self.random_weight
            total_weight += weight
            if op.op_id not in failed:
                passed_weight += weight
        score = round(passed_weight / total_weight, 4) if total_weight else 0.0
        if not execution_ok:
            return STATUS_FAIL, score
        if score >= 1.0:
            return STATUS_PASS, 1.0
        if score <= 0.0:
            return STATUS_FAIL, 0.0
        return STATUS_PARTIAL, score


class ProblemTemplate:
    """Базовый шаблон семейства. Наследники задают правила, эталон и сценарий."""

    template_id: str = ""
    version: str = "1.0.0"
    family: str = "application"
    title: str = ""
    interface: str = "def solve(command, *args):\n    ..."

    def build_spec(self, rng: Any, difficulty: str) -> ProblemSpecification:
        raise NotImplementedError

    def reference_files(self, spec: ProblemSpecification) -> Dict[str, str]:
        raise NotImplementedError

    def build_scenario(
        self, spec: ProblemSpecification, rng: Any, size: int
    ) -> List[Operation]:
        raise NotImplementedError

    def invariants(self, spec: ProblemSpecification) -> List[Invariant]:
        return []

    # --- общие помощники ---------------------------------------------------

    def scenario_size(self, difficulty: str) -> int:
        return {"L1": 10, "L2": 14, "L3": 18}.get(difficulty, 10)

    def _state_io_source(self) -> str:
        return (
            "import json\n"
            "import os\n"
            "\n"
            "STATE_FILE = 'state.json'\n"
            "\n"
            "\n"
            "def load_state(default):\n"
            "    try:\n"
            "        with open(STATE_FILE, 'r', encoding='utf-8') as handle:\n"
            "            return json.load(handle)\n"
            "    except Exception:\n"
            "        return default\n"
            "\n"
            "\n"
            "def save_state(data):\n"
            "    with open(STATE_FILE, 'w', encoding='utf-8') as handle:\n"
            "        json.dump(data, handle, sort_keys=True)\n"
        )


#: Служебные файлы валидатора. Решение модели не может их определять: иначе
#: можно подменить драйвер, операции или файл результатов.
RESERVED_FILES = frozenset({"driver.py", "series.py"})


def is_reserved_file(name: str) -> bool:
    """Служебный ли файл (по имени): драйвер, обёртка, ops/results."""
    normalized = str(name).replace("\\", "/").split("/")[-1]
    if normalized in RESERVED_FILES:
        return True
    return (
        normalized.startswith("ops_")
        or normalized.startswith("results")
        or normalized.startswith("ops.")
    ) and normalized.endswith((".jsonl", ".json"))


def files_from_answer(answer: str, spec: ProblemSpecification) -> Optional[Dict[str, str]]:
    """
    Разбирает ответ модели на файлы.

    Для L3 ожидаются блоки ``# === FILE: name ===``; для L1/L2 один блок кода
    считается ``solution.py``.
    """
    marker = "# === FILE:"
    if marker in answer:
        files: Dict[str, str] = {}
        current: Optional[str] = None
        buffer: List[str] = []
        for line in answer.splitlines():
            stripped = line.strip()
            if stripped.startswith(marker):
                if current is not None:
                    files[current] = "\n".join(buffer).strip("\n")
                current = stripped[len(marker):].strip().strip("=").strip()
                buffer = []
            elif current is not None:
                buffer.append(line)
        if current is not None:
            files[current] = "\n".join(buffer).strip("\n")
        files = {name: body for name, body in files.items() if body.strip()}
        if not files:
            return None
        if spec.requires_multi_file and "solution.py" not in files:
            return None
        if spec.requires_multi_file and len(files) < 2:
            return None
        return files
    if spec.requires_multi_file:
        return None
    return {"solution.py": answer}
