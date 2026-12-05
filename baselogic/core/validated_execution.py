"""
Внешний доверенный валидатор: код модели исполняется, вердикт считается на хосте.

Граница доверия проходит по данным, а не по процессу: исполняемая среда получает
только входные операции, а эталонные результаты, скрытые проверки и итоговый
score остаются на стороне хоста. Модель физически не может «подделать» вердикт,
потому что не знает ожидаемых значений; чтобы его получить, нужно действительно
решить задачу.

Протокол (KISS, JSONL):

1. Хост пишет ``ops.jsonl`` — по одному объекту операции в строке.
2. Доверенный ``driver.py`` импортирует решение, вызывает ``solve(op)`` для каждой
   операции и дописывает в ``results.jsonl`` строки ``{"op_id": ..., "result": ...}``
   либо ``{"op_id": ..., "error": "..."}``.
3. Хост разбирает ``results.jsonl``, сравнивает с эталоном и считает score.

Правила вердикта:

* результат операции сравнивается строго по типу и значению (``True`` ≠ ``1``,
  ``2`` ≠ ``2.0``, отсутствующий ``result`` ≠ ``null``);
* PASS возможен только при нормальном завершении исполнения: аварийный выход,
  таймаут или срабатывание лимита переводят кейс в FAIL/INVALID_CASE;
* ошибка эталона — ``INVALID_CASE`` (кейс плохой), а не вина модели;
* повторяющиеся, неизвестные и некорректные ``op_id`` фиксируются в диагностике;
* строки драйвера дописываются после кода модели, хост берёт последнюю строку
  для каждого ``op_id`` — подделанные результаты проигрывают реальным.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from baselogic.core.generated_case import (
    STATUS_FAIL,
    STATUS_INFRA_ERROR,
    STATUS_INVALID_CASE,
    STATUS_PARTIAL,
    STATUS_PASS,
    VerificationResult,
)
from baselogic.core.isolated_runner import (
    STATUS_OK,
    RunOutcome,
    run_project,
)

OPS_FILE = "ops.jsonl"
RESULTS_FILE = "results.jsonl"

#: Ограничения на объём данных протокола.
MAX_OPS = 2_000
MAX_RESULT_LINES = 5_000

#: Версия протокола проверки: входит в манифест, чтобы версии не смешивались.
VALIDATOR_VERSION = "1.2.0"
MAX_RESULT_BYTES = 2 * 1024 * 1024

_DRIVER_SOURCE = '''
"""Доверенный драйвер: читает операции, вызывает решение, пишет результаты."""
import json
import importlib

FUNC_NAME = {func_name!r}
OPS_PATH = {ops_path!r}
RESULTS_PATH = {results_path!r}
MAX_BYTES = {max_bytes!r}


def _load():
    module = importlib.import_module("solution")
    return getattr(module, FUNC_NAME, None)


def _write(handle, payload):
    handle.write(json.dumps(payload, ensure_ascii=False, default=str) + "\\n")
    handle.flush()


def main():
    import sys
    ops_path = sys.argv[1] if len(sys.argv) > 1 else OPS_PATH
    results_path = sys.argv[2] if len(sys.argv) > 2 else RESULTS_PATH
    func = _load()
    written = 0
    with open(ops_path, "r", encoding="utf-8") as ops_handle, open(
        results_path, "a", encoding="utf-8"
    ) as out:
        for line in ops_handle:
            line = line.strip()
            if not line:
                continue
            if written >= MAX_BYTES:
                _write(out, {{"op_id": None, "error": "output_limit"}})
                break
            op = json.loads(line)
            op_id = op.get("op_id")
            if func is None:
                _write(out, {{"op_id": op_id, "error": "function {{}} not found".format(FUNC_NAME)}})
                written += 1
                continue
            args = op.get("args", [])
            kwargs = op.get("kwargs", {{}})
            try:
                result = func(*args, **kwargs)
            except Exception as exc:  # ошибка решения — данные, а не сбой драйвера
                _write(out, {{"op_id": op_id, "error": "{{}}: {{}}".format(type(exc).__name__, exc)}})
                written += 1
                continue
            _write(out, {{"op_id": op_id, "result": result}})
            written += 1


main()
'''


_SERIES_SOURCE = """
\"\"\"Доверенная обёртка: несколько запусков драйвера в одном каталоге.\"\"\"
import subprocess
import sys

BATCHES = {batches!r}

for ops_path, results_path in BATCHES:
    # без -I: изолированный режим не добавляет каталог скрипта в sys.path,
    # и драйвер не смог бы импортировать solution.py
    completed = subprocess.run([sys.executable, "-B", "-E", "driver.py", ops_path, results_path])
    if completed.returncode != 0:
        sys.exit(completed.returncode)
"""


@dataclass(frozen=True)
class ValidationReport:
    """Результат проверки решения по протоколу JSONL."""

    status: str
    score: float
    total: int
    passed: int
    mismatches: List[Dict[str, Any]] = field(default_factory=list)
    execution: Dict[str, Any] = field(default_factory=dict)
    diagnostics: Dict[str, Any] = field(default_factory=dict)

    def to_verify_dict(self) -> Dict[str, Any]:
        return VerificationResult(
            status=self.status,
            score=self.score,
            checks=[
                {"check": "ops_total", "value": self.total},
                {"check": "ops_passed", "value": self.passed},
            ],
            diagnostics={
                "validator": "jsonl_reference",
                "mismatches": self.mismatches[:10],
                "execution_status": self.execution.get("status"),
                "execution_backend": self.execution.get("backend"),
                "isolation_level": self.execution.get("isolation"),
                "unsafe_execution": bool(self.execution.get("unsafe", False)),
                "stdout_preview": str(self.execution.get("stdout", ""))[:300],
                "stderr_preview": str(self.execution.get("stderr", ""))[:500],
                **self.diagnostics,
            },
        ).to_verify_dict()


def _type_name(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    if isinstance(value, list):
        return "list"
    if isinstance(value, dict):
        return "dict"
    return type(value).__name__


def values_equal(expected: Any, got: Any) -> Tuple[bool, str]:
    """
    Строгое сравнение: тип и значение.

    ``True``/``1``, ``2``/``2.0``, ``null``/отсутствие — разные ответы: иначе
    дефектные реализации проходят проверку на типах.
    """
    expected_type = _type_name(expected)
    got_type = _type_name(got)
    if expected_type != got_type:
        return False, f"тип {got_type} вместо {expected_type}"
    if expected_type == "float":
        if math.isnan(expected) and math.isnan(got):
            return True, ""
        return (expected == got, "" if expected == got else "значение float")
    if expected_type == "list":
        if len(expected) != len(got):
            return False, f"длина {len(got)} вместо {len(expected)}"
        for index, (left, right) in enumerate(zip(expected, got)):
            ok, reason = values_equal(left, right)
            if not ok:
                return False, f"[{index}]: {reason}"
        return True, ""
    if expected_type == "dict":
        if set(expected) != set(got):
            return False, "другой набор ключей"
        for key in expected:
            ok, reason = values_equal(expected[key], got[key])
            if not ok:
                return False, f"{key!r}: {reason}"
        return True, ""
    return expected == got, "" if expected == got else "значение"


def _parse_results(text: str) -> Tuple[Dict[Any, Dict[str, Any]], Dict[str, Any]]:
    """Разбирает JSONL результатов, собирая диагностику по аномалиям."""
    produced: Dict[Any, Dict[str, Any]] = {}
    duplicates: List[Any] = []
    invalid_lines: List[str] = []
    for index, line in enumerate(text.splitlines()):
        if index >= MAX_RESULT_LINES:
            invalid_lines.append("... обрезано по лимиту строк")
            break
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            invalid_lines.append(line[:80])
            continue
        if not isinstance(payload, dict) or "op_id" not in payload:
            invalid_lines.append(line[:80])
            continue
        op_id = payload["op_id"]
        if isinstance(op_id, bool) or not isinstance(op_id, (int, str)) or op_id is None:
            invalid_lines.append(str(op_id)[:80])
            continue
        if op_id in produced:
            duplicates.append(op_id)
        produced[op_id] = payload
    return produced, {"duplicate_op_ids": duplicates[:20], "invalid_lines": invalid_lines[:20]}


def _artifact_text(outcome: RunOutcome) -> str:
    text = outcome.artifacts.get(RESULTS_FILE) or ""
    if len(text) > MAX_RESULT_BYTES:
        return text[:MAX_RESULT_BYTES]
    return text


def run_validated_python(
    code: str,
    ops: Sequence[Mapping[str, Any]],
    oracle: Callable[[Mapping[str, Any]], Any],
    *,
    func_name: str = "solve",
    files: Optional[Dict[str, str]] = None,
    entry: str = "solution",
    timeout_s: float = 20.0,
    memory_mb: int = 512,
    max_output_bytes: int = 64 * 1024,
    backend: Optional[str] = None,
    trusted: bool = False,
    allow_process_fallback: bool = False,
    persist_batches: int = 1,
) -> ValidationReport:
    """
    Исполняет решение и проверяет его результаты эталоном на хосте.

    ``ops`` — операции вида ``{"op_id": ..., "args": [...], "kwargs": {...}}``.
    ``oracle`` — доверенная функция, возвращающая ожидаемый результат операции.
    ``files`` — дополнительные файлы решения (многофайловый проект).
    ``persist_batches`` > 1 — сценарий исполняется несколькими запусками в одном
    каталоге, чтобы проверить сохранение состояния между запусками.
    """
    if not ops:
        return ValidationReport(
            status=STATUS_INVALID_CASE,
            score=0.0,
            total=0,
            passed=0,
            execution={"status": "no_operations"},
        )
    if len(ops) > MAX_OPS:
        return ValidationReport(
            status=STATUS_INVALID_CASE,
            score=0.0,
            total=len(ops),
            passed=0,
            execution={"status": "too_many_operations"},
            diagnostics={"max_ops": MAX_OPS},
        )

    # Ожидания считаются на хосте. Ошибка эталона — плохой кейс, не вина модели.
    expected: Dict[Any, Any] = {}
    try:
        for op in ops:
            expected[op.get("op_id")] = oracle(op)
    except Exception as exc:  # noqa: BLE001 — любая ошибка эталона обесценивает кейс
        return ValidationReport(
            status=STATUS_INVALID_CASE,
            score=0.0,
            total=len(ops),
            passed=0,
            execution={"status": "oracle_failed"},
            diagnostics={"oracle_error": f"{type(exc).__name__}: {exc}"[:300]},
        )

    driver_source = _DRIVER_SOURCE.format(
        func_name=func_name,
        ops_path=OPS_FILE,
        results_path=RESULTS_FILE,
        max_bytes=MAX_RESULT_LINES,
    )
    project: Dict[str, str] = {"driver.py": driver_source}
    batches = max(1, int(persist_batches))
    collected: List[str] = [RESULTS_FILE]
    entry_file = "driver.py"
    if batches == 1:
        project[OPS_FILE] = "".join(
            json.dumps(dict(op), ensure_ascii=False, default=str) + "\n" for op in ops
        )
    else:
        # Персистентность проверяется несколькими запусками в одном каталоге:
        # второй процесс обязан подхватить состояние, записанное первым.
        chunk = (len(ops) + batches - 1) // batches
        batch_paths: List[List[str]] = []
        collected = []
        for index in range(batches):
            part = ops[index * chunk : (index + 1) * chunk]
            ops_name = f"ops_{index}.jsonl"
            results_name = f"results_{index}.jsonl"
            project[ops_name] = "".join(
                json.dumps(dict(op), ensure_ascii=False, default=str) + "\n"
                for op in part
            )
            batch_paths.append([ops_name, results_name])
            collected.append(results_name)
        project["series.py"] = _SERIES_SOURCE.format(batches=batch_paths)
        entry_file = "series.py"
    for name, content in (files or {}).items():
        project[name] = content
    if entry == "solution" and not files:
        project["solution.py"] = code
    outcome: RunOutcome = run_project(
        "python",
        project,
        entry=entry_file,
        timeout_s=timeout_s,
        memory_mb=memory_mb,
        max_output_bytes=max_output_bytes,
        backend=backend,
        trusted=trusted,
        allow_process_fallback=allow_process_fallback,
        collect=collected,
    )

    execution = {
        "status": outcome.status,
        "backend": outcome.backend,
        "isolation": outcome.isolation,
        "unsafe": outcome.unsafe,
        "stdout": outcome.stdout,
        "stderr": outcome.stderr,
        "duration_ms": outcome.duration_ms,
    }

    if outcome.is_environment_problem():
        return ValidationReport(
            status=STATUS_INFRA_ERROR,
            score=0.0,
            total=len(ops),
            passed=0,
            execution=execution,
        )

    combined = "\n".join(outcome.artifacts.get(name, "") for name in collected)
    produced, anomalies = _parse_results(combined[:MAX_RESULT_BYTES])
    known_ids = {op.get("op_id") for op in ops}
    anomalies["unknown_op_ids"] = [
        op_id for op_id in produced if op_id not in known_ids
    ][:20]

    mismatches: List[Dict[str, Any]] = []
    passed = 0
    for op in ops:
        op_id = op.get("op_id")
        got = produced.get(op_id)
        if got is None:
            mismatches.append({"op_id": op_id, "error": "нет результата"})
            continue
        if got.get("error") is not None:
            mismatches.append({"op_id": op_id, "error": str(got["error"])[:200]})
            continue
        if "result" not in got:
            mismatches.append({"op_id": op_id, "error": "в ответе нет поля result"})
            continue
        ok, reason = values_equal(expected[op_id], got.get("result"))
        if not ok:
            mismatches.append(
                {
                    "op_id": op_id,
                    "expected": str(expected[op_id])[:120],
                    "got": str(got.get("result"))[:120],
                    "reason": reason,
                }
            )
            continue
        passed += 1

    total = len(ops)
    score = round(passed / total, 4) if total else 0.0
    if outcome.status != STATUS_OK:
        # Аварийное завершение не даёт PASS, даже если часть результатов совпала:
        # процесс мог умереть на середине, а недописанное — не «верно».
        status = STATUS_FAIL
        anomalies["execution_failed"] = outcome.status
    elif passed == total:
        status = STATUS_PASS
    elif passed == 0:
        status = STATUS_FAIL
    else:
        status = STATUS_PARTIAL

    return ValidationReport(
        status=status,
        score=score,
        total=total,
        passed=passed,
        mismatches=mismatches,
        execution=execution,
        diagnostics={"anomalies": anomalies, "max_result_bytes": MAX_RESULT_BYTES},
    )
