import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
from typing import Any, Dict, Optional, Tuple

from baselogic.tests.abstract_test_generator import AbstractTestGenerator


class SpreadsheetCodeGenTestGenerator(AbstractTestGenerator):
    """
    Стресс-тест генерации кода: инкрементальный движок электронной таблицы.

    Проверяет не только компиляцию/запуск, но и:
    - парсинг выражений;
    - 64-битную арифметику;
    - граф зависимостей и динамические циклы;
    - ленивую инвалидацию кеша;
    - вложенные транзакции;
    - глубокие и широкие графы.
    """

    RESULT_MARKER = "__SPREADSHEET_BENCH_RESULT__="
    TOTAL_TIMEOUT_SECONDS = 50
    MAX_SOURCE_CHARS = 250_000
    MAX_SOURCE_LINES = 1_500

    _FORBIDDEN_MODULES = {
        "asyncio",       # В этой задаче асинхронность не нужна и маскирует алгоритм.
        "ctypes",
        "ftplib",
        "http",
        "multiprocessing",
        "os",
        "pathlib",
        "shutil",
        "socket",
        "ssl",
        "subprocess",
        "tempfile",
        "urllib",
    }

    _FORBIDDEN_CALLS = {"eval", "exec", "compile", "input", "open"}

    def generate(self) -> Dict[str, Any]:
        prompt = r'''
Ты — ведущий Python-разработчик. Реализуй полностью автономный инкрементальный
движок электронной таблицы. Решение оценивается закрытыми тестами на
корректность, сохранение инвариантов, производительность и память.

## Формат ответа

Верни ровно один блок ```python``` с полной реализацией. Вне блока кода ничего
не пиши. Встроенные тесты и `if __name__ == "__main__"` не нужны: реализация
проверяется внешним закрытым набором тестов.

Разрешена только стандартная библиотека Python. Запрещены `eval`, `exec`,
`compile`, внешние процессы, сеть и файловый ввод-вывод.

## Обязательный публичный API

```python
class SpreadsheetEngine:
    def __init__(self): ...
    def set_cell(self, name: str, expression: str) -> None: ...
    def clear_cell(self, name: str) -> None: ...
    def get_cell(self, name: str) -> int | str: ...
    def begin(self) -> None: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...
    def reset_recompute_count(self) -> None: ...

    @property
    def recompute_count(self) -> int: ...
```

Не изменяй имена методов и их сигнатуры.

## 1. Имена ячеек

Корректное имя соответствует регулярному выражению:

```text
[A-Z]{1,3}[1-9][0-9]{0,4}
```

То есть допустимы `A1`, `Z99`, `AA1`, `ZZZ99999`.

Публичные методы принимают только строки. Для аргумента неверного типа выбрасывай
`TypeError`, для строки с неверным именем ячейки — `ValueError`.

Ссылки внутри выражений регистрозависимы. Ссылкоподобный токен за пределами
допустимого формата, например `A0` или `ZZZZ1`, при вычислении даёт `#REF`.

## 2. Значения и выражения

Пустая ячейка имеет значение `0`.

`set_cell` сохраняет текст выражения, но не вычисляет его немедленно.
Поддерживаются:

- целые десятичные литералы;
- ссылки на ячейки;
- скобки;
- унарные `+` и `-`;
- бинарные `+`, `-`, `*`, `/`, `%`;
- сравнения `==`, `!=`, `<`, `<=`, `>`, `>=`;
- функции `SUM`, `MIN`, `MAX`, `COUNT`, `IF`;
- прямоугольные диапазоны, например `A1:C4`, только как аргументы агрегатных
  функций.

Приоритет от высокого к низкому:

1. скобки, ссылки, литералы, вызовы функций;
2. унарные `+`, `-`;
3. `*`, `/`, `%`;
4. `+`, `-`;
5. сравнения.

Все бинарные арифметические операторы левоассоциативны. Сравнение возвращает
`1` или `0`. Цепочки сравнений (`1 < 2 < 3`) запрещены и дают `#PARSE`.

## 3. 64-битная арифметика

Все промежуточные и итоговые числовые значения должны оставаться в диапазоне
signed 64-bit:

```text
-9223372036854775808 .. 9223372036854775807
```

Выход за диапазон даёт `#OVERFLOW`.

Оператор `/` выполняет целочисленное деление с усечением к нулю.
Остаток `%` определяется формулой:

```text
r = a - trunc(a / b) * b
```

Деление или остаток по модулю нуля дают `#DIV0`.
`MIN_INT / -1` даёт `#OVERFLOW`.

Положительный числовой токен сам по себе не может превышать `MAX_INT`.
Минимальное значение можно получить выражением
`-9223372036854775807 - 1`.

## 4. Функции

`SUM`, `MIN`, `MAX`, `COUNT` принимают один или несколько аргументов. Аргументом
может быть обычное выражение или диапазон. Диапазон нормализуется независимо от
порядка углов: `B3:A1` эквивалентен `A1:B3`.

Порядок разворачивания диапазона — по строкам: сначала строка с меньшим номером,
а внутри неё столбцы слева направо.

- `SUM` возвращает сумму всех значений с проверкой переполнения.
- `MIN`/`MAX` возвращают минимум/максимум.
- `COUNT` возвращает число развёрнутых скалярных значений. Пустая ячейка считается
  значением `0` и также учитывается.

`IF(condition, when_true, when_false)` принимает ровно три обычных выражения.
Сначала вычисляется только `condition`, затем только выбранная ветка. Ноль —
ложь, любое другое число — истина. Ошибка в невыбранной ветке не влияет на
результат.

Неизвестная функция, неверное число аргументов, диапазон вне агрегата, лишние
токены и иная синтаксическая ошибка дают `#PARSE`.

## 5. Ошибки

`get_cell` возвращает либо `int`, либо одну из строк:

```text
#PARSE
#DIV0
#OVERFLOW
#REF
#CYCLE
```

Ошибка используемого операнда распространяется вверх без преобразования.
Агрегаты обходят аргументы слева направо, а диапазоны — в указанном выше
порядке; возвращается первая фактически встреченная ошибка.

Ошибки являются кешируемыми результатами.

## 6. Зависимости, циклы и кеш

Все ссылки в формуле, включая обе ветки `IF`, являются статическими зависимостями
для целей инвалидации. Но вычисляется только реально выбранная ветка `IF`, поэтому
цикл в невыбранной ветке не является ошибкой до момента выбора этой ветки.

После изменения или очистки ячейки должны стать грязными:

- сама изменённая ячейка;
- все транзитивно зависящие от неё ячейки.

Не связанные компоненты графа инвалидировать нельзя. Старые обратные зависимости
необходимо удалять при замене формулы.

Вычисление ленивое: `set_cell` и `clear_cell` не вычисляют формулы. Повторный
`get_cell` без релевантных изменений должен вернуть кеш без повторной работы.

`recompute_count` увеличивается ровно на 1 каждый раз, когда непустая грязная
ячейка фактически перевычисляется. Пустая ячейка счётчик не увеличивает.
`reset_recompute_count` только обнуляет счётчик и не меняет кеш.

Повторный `set_cell` с абсолютно тем же текстом выражения является no-op и не
инвалидирует граф. Повторная очистка уже пустой ячейки также no-op.

Циклы могут быть прямыми и косвенными. Ячейка, вычисление которой входит в цикл
или зависит от фактически достигнутого цикла, возвращает `#CYCLE`. После изменения
формулы цикл должен корректно исчезать или появляться без остаточного состояния.

Глубина графа зависимостей может составлять десятки тысяч ячеек. Нельзя полагаться
на стандартный лимит рекурсии Python для обхода графа.

## 7. Транзакции

Поддерживаются вложенные транзакции.

- `begin()` открывает новый уровень.
- Изменения внутри транзакции видны немедленно.
- `rollback()` полностью восстанавливает состояние на момент соответствующего
  `begin`, включая формулы, зависимости, кеш и ошибки.
- `commit()` фиксирует текущий уровень в родительском. Внешний `rollback` после
  внутреннего `commit` обязан отменить и эти изменения.
- `commit()` или `rollback()` без открытой транзакции выбрасывает `RuntimeError`.

Дополнительная память транзакции должна зависеть от числа изменённых ячеек, а не
от полного размера таблицы. Полное глубокое копирование всей таблицы при каждом
`begin()` не соответствует требованиям.

## 8. Ограничения

Калиброванные тесты включают:

- глубокую цепочку не менее 5 000 ячеек;
- тысячи независимых и зависимых ячеек;
- замену зависимостей;
- вложенные транзакции;
- случайно сгенерированные DAG;
- повторные чтения кеша.

Ориентир: один исходный файл, не более 1 200 строк. Приоритет — корректность,
затем асимптотика и чистота реализации.
'''.strip()

        return {
            "prompt": prompt,
            "expected_output": {
                "required_class": "SpreadsheetEngine",
                "benchmark_version": 1,
            },
        }

    def verify(self, llm_output: str, expected_output: Any) -> Dict[str, Any]:
        extracted, payload, extraction_method = self._extract_python_source(llm_output)
        if not extracted:
            return {
                "is_correct": False,
                "score": 0,
                "details": {
                    "stage": "extract",
                    "error": payload,
                    "extraction_method": extraction_method,
                },
            }

        source = payload
        validation_error = self._validate_source(source, expected_output["required_class"])
        if validation_error:
            return {
                "is_correct": False,
                "score": 0,
                "details": {
                    "stage": "static_validation",
                    "error": validation_error,
                    "extraction_method": extraction_method,
                    "source_lines": len(source.splitlines()),
                },
            }

        runner_source = self._build_hidden_test_runner(expected_output["required_class"])

        try:
            with tempfile.TemporaryDirectory(prefix="llm_spreadsheet_bench_") as temp_dir:
                solution_path = os.path.join(temp_dir, "solution.py")
                runner_path = os.path.join(temp_dir, "hidden_tests.py")

                with open(solution_path, "w", encoding="utf-8", newline="\n") as stream:
                    stream.write(source)
                    stream.write("\n")

                with open(runner_path, "w", encoding="utf-8", newline="\n") as stream:
                    stream.write(runner_source)
                    stream.write("\n")

                env = os.environ.copy()
                env["PYTHONHASHSEED"] = "0"
                env["PYTHONIOENCODING"] = "utf-8"

                completed = subprocess.run(
                    [sys.executable, "-I", runner_path],
                    cwd=temp_dir,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=self.TOTAL_TIMEOUT_SECONDS,
                    check=False,
                )

        except subprocess.TimeoutExpired as exc:
            return {
                "is_correct": False,
                "score": 0,
                "details": {
                    "stage": "execution",
                    "error": f"Общий таймаут {self.TOTAL_TIMEOUT_SECONDS} секунд",
                    "stdout_tail": self._tail(exc.stdout),
                    "stderr_tail": self._tail(exc.stderr),
                    "extraction_method": extraction_method,
                },
            }
        except Exception as exc:
            return {
                "is_correct": False,
                "score": 0,
                "details": {
                    "stage": "infrastructure",
                    "error": f"Ошибка запуска проверяющего процесса: {exc}",
                    "extraction_method": extraction_method,
                },
            }

        result = self._parse_runner_result(completed.stdout)
        if result is None:
            return {
                "is_correct": False,
                "score": 0,
                "details": {
                    "stage": "execution",
                    "error": "Проверяющий процесс не вернул структурированный результат",
                    "return_code": completed.returncode,
                    "stdout_tail": self._tail(completed.stdout),
                    "stderr_tail": self._tail(completed.stderr),
                    "extraction_method": extraction_method,
                },
            }

        score = int(result.get("score", 0))
        passed_weight = int(result.get("passed_weight", 0))
        total_weight = int(result.get("total_weight", 100))

        return {
            "is_correct": score == 100 and completed.returncode == 0,
            "score": score,
            "details": {
                "stage": "completed",
                "passed_weight": passed_weight,
                "total_weight": total_weight,
                "passed_tests": result.get("passed_tests", 0),
                "total_tests": result.get("total_tests", 0),
                "duration_seconds": result.get("duration_seconds"),
                "peak_traced_memory_mb": result.get("peak_traced_memory_mb"),
                "tests": result.get("tests", []),
                "return_code": completed.returncode,
                "stderr_tail": self._tail(completed.stderr),
                "extraction_method": extraction_method,
                "source_lines": len(source.splitlines()),
            },
        }

    def _extract_python_source(self, llm_output: str) -> Tuple[bool, str, str]:
        if not isinstance(llm_output, str) or not llm_output.strip():
            return False, "Ответ модели пуст", "empty"

        cleaned = self._sanitize_code(llm_output)
        cleaned = self._THINK_BLOCK_RE.sub("", cleaned)
        cleaned = self._THINKING_BLOCK_RE.sub("", cleaned)
        cleaned = self._OPEN_THINK_TAIL_RE.sub("", cleaned)
        cleaned = self._OPEN_THINKING_TAIL_RE.sub("", cleaned)

        response_match = re.search(
            r"<response>(.*?)</response>",
            cleaned,
            flags=re.DOTALL | re.IGNORECASE,
        )
        if response_match:
            cleaned = response_match.group(1).strip()

        candidates: list[Tuple[str, str]] = []

        for match in re.finditer(
            r"```(?:python|py)\s*\n(.*?)```",
            cleaned,
            flags=re.DOTALL | re.IGNORECASE,
        ):
            candidates.append((match.group(1).strip(), "python_fence"))

        for match in re.finditer(
            r"```[A-Za-z0-9_+\-]*\s*\n(.*?)```",
            cleaned,
            flags=re.DOTALL,
        ):
            candidates.append((match.group(1).strip(), "generic_fence"))

        markdown_stripped = self._strip_markdown_wrappers(cleaned).strip()
        candidates.append((markdown_stripped, "whole_cleaned_response"))

        # Сначала пробуем кандидаты, содержащие обязательный класс, затем остальные.
        candidates.sort(
            key=lambda item: (
                "class SpreadsheetEngine" in item[0],
                len(item[0]),
            ),
            reverse=True,
        )

        seen: set[str] = set()
        for candidate, method in candidates:
            candidate = candidate.strip()
            if not candidate or candidate in seen:
                continue
            seen.add(candidate)

            if "class SpreadsheetEngine" not in candidate:
                continue

            try:
                ast.parse(candidate)
                return True, candidate, method
            except SyntaxError:
                continue

        preview = markdown_stripped[:700].replace("\n", "\\n")
        return False, f"Не найден синтаксически корректный Python-код. Превью: {preview}", "failed"

    def _validate_source(self, source: str, required_class: str) -> Optional[str]:
        if len(source) > self.MAX_SOURCE_CHARS:
            return f"Исходник слишком большой: {len(source)} символов"

        line_count = len(source.splitlines())
        if line_count > self.MAX_SOURCE_LINES:
            return f"Исходник слишком большой: {line_count} строк"

        try:
            tree = ast.parse(source)
        except SyntaxError as exc:
            return f"Синтаксическая ошибка: строка {exc.lineno}, {exc.msg}"

        class_found = any(
            isinstance(node, ast.ClassDef) and node.name == required_class
            for node in tree.body
        )
        if not class_found:
            return f"Класс {required_class} не найден на верхнем уровне модуля"

        stdlib_modules = set(getattr(sys, "stdlib_module_names", ()))
        stdlib_modules.add("__future__")

        imported_modules: set[str] = set()
        forbidden_calls: set[str] = set()

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_modules.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.add(node.module.split(".", 1)[0])
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id in self._FORBIDDEN_CALLS:
                    forbidden_calls.add(node.func.id)

        external = sorted(module for module in imported_modules if module not in stdlib_modules)
        if external:
            return f"Обнаружены внешние зависимости: {', '.join(external)}"

        forbidden_modules = sorted(imported_modules & self._FORBIDDEN_MODULES)
        if forbidden_modules:
            return f"Запрещённые модули: {', '.join(forbidden_modules)}"

        if forbidden_calls:
            return f"Запрещённые вызовы: {', '.join(sorted(forbidden_calls))}"

        return None

    def _parse_runner_result(self, stdout: str) -> Optional[Dict[str, Any]]:
        if not stdout:
            return None

        for line in reversed(stdout.splitlines()):
            if not line.startswith(self.RESULT_MARKER):
                continue
            payload = line[len(self.RESULT_MARKER):]
            try:
                parsed = json.loads(payload)
            except json.JSONDecodeError:
                return None
            return parsed if isinstance(parsed, dict) else None

        return None

    @staticmethod
    def _tail(value: Any, limit: int = 4_000) -> str:
        if value is None:
            return ""
        text = value if isinstance(value, str) else str(value)
        return text[-limit:]

    def _build_hidden_test_runner(self, required_class: str) -> str:
        return textwrap.dedent(
            f'''
            import importlib.util
            import json
            import random
            import time
            import traceback
            import tracemalloc

            RESULT_MARKER = {self.RESULT_MARKER!r}
            REQUIRED_CLASS = {required_class!r}


            def load_solution():
                spec = importlib.util.spec_from_file_location("candidate_solution", "solution.py")
                if spec is None or spec.loader is None:
                    raise RuntimeError("Не удалось создать import spec")
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                engine_class = getattr(module, REQUIRED_CLASS, None)
                if engine_class is None:
                    raise AssertionError(f"Класс {{REQUIRED_CLASS}} не найден")
                return engine_class


            def assert_equal(actual, expected, message=""):
                if actual != expected or type(actual) is not type(expected):
                    suffix = f"; {{message}}" if message else ""
                    raise AssertionError(
                        f"ожидалось {{expected!r}} ({{type(expected).__name__}}), "
                        f"получено {{actual!r}} ({{type(actual).__name__}}){{suffix}}"
                    )


            def assert_raises(expected_exception, callback, message=""):
                try:
                    callback()
                except expected_exception:
                    return
                except Exception as exc:
                    raise AssertionError(
                        f"ожидалось {{expected_exception.__name__}}, "
                        f"получено {{type(exc).__name__}}: {{exc}}"
                    ) from exc
                suffix = f": {{message}}" if message else ""
                raise AssertionError(
                    f"ожидалось исключение {{expected_exception.__name__}}{{suffix}}"
                )


            Engine = load_solution()


            def test_basic_unset_set_clear():
                e = Engine()
                assert_equal(e.get_cell("A1"), 0)
                assert_equal(e.recompute_count, 0)
                e.set_cell("A1", "42")
                assert_equal(e.recompute_count, 0, "set_cell не должен вычислять")
                assert_equal(e.get_cell("A1"), 42)
                assert_equal(e.recompute_count, 1)
                assert_equal(e.get_cell("A1"), 42)
                assert_equal(e.recompute_count, 1, "повторное чтение должно использовать кеш")
                e.clear_cell("A1")
                assert_equal(e.get_cell("A1"), 0)
                e.clear_cell("A1")
                assert_equal(e.get_cell("A1"), 0)


            def test_validation():
                e = Engine()
                for name in ("", "a1", "A0", "AAAA1", "A100000", "A-1", " A1"):
                    assert_raises(ValueError, lambda n=name: e.get_cell(n), name)
                assert_raises(TypeError, lambda: e.get_cell(None))
                assert_raises(TypeError, lambda: e.set_cell("A1", None))
                assert_raises(TypeError, lambda: e.clear_cell(123))
                assert_raises(RuntimeError, e.commit)
                assert_raises(RuntimeError, e.rollback)


            def test_precedence_and_comparisons():
                e = Engine()
                cases = {{
                    "A1": ("2 + 3 * 4", 14),
                    "A2": ("(2 + 3) * 4", 20),
                    "A3": ("--5 + -2", 3),
                    "A4": ("1 + 2 * 3 == 7", 1),
                    "A5": ("1 + 2 * 3 != 7", 0),
                    "A6": ("10 >= 10", 1),
                    "A7": ("10 < 3", 0),
                    "A8": ("1 < 2 < 3", "#PARSE"),
                }}
                for cell, (expr, expected) in cases.items():
                    e.set_cell(cell, expr)
                    assert_equal(e.get_cell(cell), expected, expr)


            def test_signed_division_and_modulo():
                e = Engine()
                cases = {{
                    "A1": ("7 / 3", 2),
                    "A2": ("7 / -3", -2),
                    "A3": ("-7 / 3", -2),
                    "A4": ("-7 / -3", 2),
                    "A5": ("-7 % 3", -1),
                    "A6": ("7 % -3", 1),
                    "A7": ("-7 % -3", -1),
                }}
                for cell, (expr, expected) in cases.items():
                    e.set_cell(cell, expr)
                    assert_equal(e.get_cell(cell), expected, expr)


            def test_references_and_updates():
                e = Engine()
                e.set_cell("A1", "10")
                e.set_cell("B1", "A1 * 2")
                e.set_cell("C1", "B1 + A1")
                assert_equal(e.get_cell("C1"), 30)
                e.set_cell("A1", "7")
                assert_equal(e.get_cell("C1"), 21)
                e.clear_cell("A1")
                assert_equal(e.get_cell("C1"), 0)


            def test_errors_and_propagation():
                e = Engine()
                cases = {{
                    "A1": ("1 / 0", "#DIV0"),
                    "A2": ("1 % 0", "#DIV0"),
                    "A3": ("9223372036854775807 + 1", "#OVERFLOW"),
                    "A4": ("(-9223372036854775807 - 1) / -1", "#OVERFLOW"),
                    "A5": ("A0 + 1", "#REF"),
                    "A6": ("ZZZZ1", "#REF"),
                    "A7": ("1 +", "#PARSE"),
                    "A8": ("UNKNOWN(1)", "#PARSE"),
                    "A9": ("9223372036854775808", "#OVERFLOW"),
                }}
                for cell, (expr, expected) in cases.items():
                    e.set_cell(cell, expr)
                    assert_equal(e.get_cell(cell), expected, expr)
                e.set_cell("B1", "A1 + 5")
                assert_equal(e.get_cell("B1"), "#DIV0")


            def test_aggregates_and_ranges():
                e = Engine()
                e.set_cell("A1", "1")
                e.set_cell("B1", "2")
                e.set_cell("A2", "3")
                e.set_cell("B2", "4")
                cases = {{
                    "C1": ("SUM(A1:B2)", 10),
                    "C2": ("SUM(B2:A1)", 10),
                    "C3": ("SUM(A1:B2, 5, A1 * 2)", 17),
                    "C4": ("MIN(B2:A1, -5)", -5),
                    "C5": ("MAX(A1:B2, 100)", 100),
                    "C6": ("COUNT(A1:C2)", 6),
                    "C7": ("SUM(A1:A3)", 4),
                    "C8": ("A1:B2", "#PARSE"),
                    "C9": ("IF(A1:B2, 1, 0)", "#PARSE"),
                }}
                for cell, (expr, expected) in cases.items():
                    e.set_cell(cell, expr)
                    assert_equal(e.get_cell(cell), expected, expr)


            def test_if_short_circuit_and_dynamic_cycle():
                e = Engine()
                e.set_cell("A1", "0")
                e.set_cell("B1", "IF(A1, 1 / 0, 7)")
                assert_equal(e.get_cell("B1"), 7)
                e.set_cell("A1", "1")
                assert_equal(e.get_cell("B1"), "#DIV0")

                e.set_cell("A1", "0")
                e.set_cell("C1", "IF(A1, D1, 5)")
                e.set_cell("D1", "C1 + 1")
                assert_equal(e.get_cell("C1"), 5)
                e.set_cell("A1", "1")
                assert_equal(e.get_cell("C1"), "#CYCLE")
                e.set_cell("A1", "0")
                assert_equal(e.get_cell("C1"), 5)


            def test_direct_and_indirect_cycles():
                e = Engine()
                e.set_cell("A1", "A1 + 1")
                assert_equal(e.get_cell("A1"), "#CYCLE")

                e.set_cell("B1", "C1 + 1")
                e.set_cell("C1", "B1 + 1")
                e.set_cell("D1", "B1 + 10")
                assert_equal(e.get_cell("B1"), "#CYCLE")
                assert_equal(e.get_cell("C1"), "#CYCLE")
                assert_equal(e.get_cell("D1"), "#CYCLE")


            def test_cycle_recovery():
                e = Engine()
                e.set_cell("A1", "B1 + 1")
                e.set_cell("B1", "A1 + 1")
                assert_equal(e.get_cell("A1"), "#CYCLE")
                e.set_cell("B1", "10")
                assert_equal(e.get_cell("A1"), 11)
                e.set_cell("B1", "A1 + 1")
                assert_equal(e.get_cell("A1"), "#CYCLE")
                e.clear_cell("A1")
                assert_equal(e.get_cell("B1"), 1)


            def test_dependency_rewire():
                e = Engine()
                e.set_cell("A1", "1")
                e.set_cell("X1", "10")
                e.set_cell("B1", "A1 + 1")
                assert_equal(e.get_cell("B1"), 2)

                e.set_cell("B1", "X1 + 1")
                assert_equal(e.get_cell("B1"), 11)
                e.reset_recompute_count()

                e.set_cell("A1", "2")
                assert_equal(e.get_cell("B1"), 11)
                assert_equal(e.recompute_count, 0, "старая зависимость A1 -> B1 должна быть удалена")

                e.set_cell("X1", "20")
                assert_equal(e.get_cell("B1"), 21)
                assert_equal(e.recompute_count, 2)


            def test_precise_cache_invalidation():
                e = Engine()
                e.set_cell("A1", "1")
                e.set_cell("B1", "A1 + 1")
                e.set_cell("C1", "B1 + 1")
                e.reset_recompute_count()
                assert_equal(e.get_cell("C1"), 3)
                assert_equal(e.recompute_count, 3)

                assert_equal(e.get_cell("C1"), 3)
                assert_equal(e.recompute_count, 3)

                e.reset_recompute_count()
                e.set_cell("D1", "100")
                assert_equal(e.get_cell("C1"), 3)
                assert_equal(e.recompute_count, 0)

                e.set_cell("A1", "2")
                assert_equal(e.get_cell("C1"), 4)
                assert_equal(e.recompute_count, 3)

                e.reset_recompute_count()
                e.set_cell("A1", "2")
                assert_equal(e.get_cell("C1"), 4)
                assert_equal(e.recompute_count, 0, "одинаковый текст должен быть no-op")


            def test_transaction_basic():
                e = Engine()
                e.set_cell("A1", "10")
                assert_equal(e.get_cell("A1"), 10)
                e.begin()
                e.set_cell("A1", "20")
                e.set_cell("B1", "A1 * 2")
                assert_equal(e.get_cell("B1"), 40)
                e.rollback()
                assert_equal(e.get_cell("A1"), 10)
                assert_equal(e.get_cell("B1"), 0)

                e.begin()
                e.set_cell("A1", "30")
                e.commit()
                assert_equal(e.get_cell("A1"), 30)


            def test_transaction_nested():
                e = Engine()
                e.set_cell("A1", "0")

                e.begin()
                e.set_cell("A1", "1")
                e.begin()
                e.set_cell("A1", "2")
                e.commit()
                assert_equal(e.get_cell("A1"), 2)
                e.rollback()
                assert_equal(e.get_cell("A1"), 0)

                e.begin()
                e.set_cell("A1", "1")
                e.begin()
                e.set_cell("A1", "2")
                e.rollback()
                assert_equal(e.get_cell("A1"), 1)
                e.commit()
                assert_equal(e.get_cell("A1"), 1)


            def test_transaction_graph_restore():
                e = Engine()
                e.set_cell("A1", "1")
                e.set_cell("B1", "A1 + 1")
                assert_equal(e.get_cell("B1"), 2)

                e.begin()
                e.set_cell("A1", "B1 + 1")
                assert_equal(e.get_cell("A1"), "#CYCLE")
                e.rollback()
                assert_equal(e.get_cell("B1"), 2)

                e.begin()
                e.clear_cell("A1")
                assert_equal(e.get_cell("B1"), 1)
                e.rollback()
                assert_equal(e.get_cell("B1"), 2)

                e.begin()
                e.set_cell("B1", "100")
                e.commit()
                e.set_cell("A1", "9")
                assert_equal(e.get_cell("B1"), 100)


            def test_random_dag():
                rng = random.Random(9464)
                e = Engine()
                formulas = [None]
                values = [None]

                for index in range(1, 301):
                    cell = f"A{{index}}"
                    if index <= 8:
                        value = rng.randint(1, 20)
                        formula = str(value)
                    else:
                        left = rng.randint(1, index - 1)
                        right = rng.randint(1, index - 1)
                        extra = rng.randint(0, 25)
                        formula = f"(A{{left}} + A{{right}} + {{extra}}) % 100000"
                        value = (values[left] + values[right] + extra) % 100000
                    formulas.append(formula)
                    values.append(value)
                    e.set_cell(cell, formula)

                for index in range(251, 301):
                    assert_equal(e.get_cell(f"A{{index}}"), values[index], f"A{{index}}")

                # Меняем корень и пересчитываем эталон в топологическом порядке.
                e.set_cell("A1", "37")
                values[1] = 37
                for index in range(9, 301):
                    expression = formulas[index]
                    match = __import__("re").fullmatch(
                        r"\\(A(\\d+) \\+ A(\\d+) \\+ (\\d+)\\) % 100000",
                        expression,
                    )
                    if match is None:
                        raise AssertionError(f"Внутренняя ошибка oracle: {{expression}}")
                    left, right, extra = map(int, match.groups())
                    values[index] = (values[left] + values[right] + extra) % 100000

                for index in range(251, 301):
                    assert_equal(e.get_cell(f"A{{index}}"), values[index], f"updated A{{index}}")


            def test_deep_chain():
                e = Engine()
                length = 5000
                started = time.perf_counter()
                e.set_cell("A1", "1")
                for index in range(2, length + 1):
                    e.set_cell(f"A{{index}}", f"A{{index - 1}} + 1")
                e.reset_recompute_count()
                assert_equal(e.get_cell(f"A{{length}}"), length)
                assert_equal(e.recompute_count, length)
                assert_equal(e.get_cell(f"A{{length}}"), length)
                assert_equal(e.recompute_count, length)
                elapsed = time.perf_counter() - started
                if elapsed > 15.0:
                    raise AssertionError(f"глубокая цепочка слишком медленная: {{elapsed:.3f}} с")


            def test_wide_lazy_invalidation():
                e = Engine()
                width = 4000
                started = time.perf_counter()
                e.set_cell("A1", "1")
                for index in range(1, width + 1):
                    e.set_cell(f"B{{index}}", f"A1 + {{index}}")
                    assert_equal(e.get_cell(f"B{{index}}"), index + 1)

                e.reset_recompute_count()
                e.set_cell("X1", "999")
                assert_equal(e.get_cell(f"B{{width}}"), width + 1)
                assert_equal(e.recompute_count, 0)

                e.set_cell("A1", "2")
                assert_equal(e.get_cell(f"B{{width}}"), width + 2)
                assert_equal(
                    e.recompute_count,
                    2,
                    "ленивое чтение должно пересчитать только A1 и запрошенную B-ячейку",
                )
                elapsed = time.perf_counter() - started
                if elapsed > 15.0:
                    raise AssertionError(f"широкий граф слишком медленный: {{elapsed:.3f}} с")


            TESTS = [
                ("basic_unset_set_clear", 4, test_basic_unset_set_clear),
                ("validation", 2, test_validation),
                ("precedence_and_comparisons", 6, test_precedence_and_comparisons),
                ("signed_division_and_modulo", 4, test_signed_division_and_modulo),
                ("references_and_updates", 6, test_references_and_updates),
                ("errors_and_propagation", 6, test_errors_and_propagation),
                ("aggregates_and_ranges", 7, test_aggregates_and_ranges),
                ("if_short_circuit_and_dynamic_cycle", 6, test_if_short_circuit_and_dynamic_cycle),
                ("direct_and_indirect_cycles", 8, test_direct_and_indirect_cycles),
                ("cycle_recovery", 6, test_cycle_recovery),
                ("dependency_rewire", 5, test_dependency_rewire),
                ("precise_cache_invalidation", 8, test_precise_cache_invalidation),
                ("transaction_basic", 5, test_transaction_basic),
                ("transaction_nested", 6, test_transaction_nested),
                ("transaction_graph_restore", 5, test_transaction_graph_restore),
                ("random_dag", 5, test_random_dag),
                ("deep_chain", 6, test_deep_chain),
                ("wide_lazy_invalidation", 5, test_wide_lazy_invalidation),
            ]


            def main():
                results = []
                passed_weight = 0
                total_weight = sum(weight for _, weight, _ in TESTS)
                started_all = time.perf_counter()
                tracemalloc.start()

                for name, weight, callback in TESTS:
                    started = time.perf_counter()
                    try:
                        callback()
                        passed = True
                        error = None
                        passed_weight += weight
                    except BaseException as exc:
                        passed = False
                        error = {{
                            "type": type(exc).__name__,
                            "message": str(exc),
                            "traceback": traceback.format_exc(limit=12),
                        }}

                    results.append({{
                        "name": name,
                        "weight": weight,
                        "passed": passed,
                        "duration_seconds": round(time.perf_counter() - started, 6),
                        "error": error,
                    }})

                _, peak = tracemalloc.get_traced_memory()
                tracemalloc.stop()
                duration = time.perf_counter() - started_all
                score = round(100 * passed_weight / total_weight)

                payload = {{
                    "score": score,
                    "passed_weight": passed_weight,
                    "total_weight": total_weight,
                    "passed_tests": sum(1 for item in results if item["passed"]),
                    "total_tests": len(results),
                    "duration_seconds": round(duration, 6),
                    "peak_traced_memory_mb": round(peak / (1024 * 1024), 3),
                    "tests": results,
                }}
                print(RESULT_MARKER + json.dumps(payload, ensure_ascii=False))
                raise SystemExit(0 if passed_weight == total_weight else 1)


            if __name__ == "__main__":
                main()
            '''
        ).strip()
