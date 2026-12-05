"""
Внешний доверенный валидатор: код модели исполняется, вердикт считается на хосте.

Граница доверия проходит по данным, а не по процессу: контейнер (или процесс)
получает только входные операции, а эталонные результаты, скрытые проверки и
итоговый score остаются на стороне хоста. Модель физически не может «подделать»
вердикт, потому что не знает ожидаемых значений; чтобы его получить, нужно
действительно решить задачу.

Протокол (KISS, JSONL):

1. Хост пишет ``ops.jsonl`` — по одному объекту операции в строке.
2. Доверенный ``driver.py`` импортирует ``solution.py`` (код модели), вызывает
   ``solve(op)`` для каждой операции и дописывает в ``results.jsonl`` строки
   ``{"op_id": ..., "result": ...}`` либо ``{"op_id": ..., "error": "..."}``.
3. Хост читает ``results.jsonl``, сравнивает с эталоном, считает score.

Если код модели пишет фальшивые результаты, они отбрасываются: строки драйвера
дописываются после исполнения модуля модели, и хост берёт **последнюю** строку
для каждого ``op_id``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

from baselogic.core.generated_case import (
    STATUS_FAIL,
    STATUS_INFRA_ERROR,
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

_DRIVER_SOURCE = '''
"""Доверенный драйвер: читает операции, вызывает решение, пишет результаты."""
import json
import importlib

FUNC_NAME = {func_name!r}
OPS_PATH = {ops_path!r}
RESULTS_PATH = {results_path!r}


def _load():
    module = importlib.import_module("solution")
    func = getattr(module, FUNC_NAME, None)
    if func is None:
        return None
    return func


def _write(handle, payload):
    handle.write(json.dumps(payload, ensure_ascii=False) + "\\n")
    handle.flush()


def main():
    func = _load()
    with open(OPS_PATH, "r", encoding="utf-8") as ops_handle, open(
        RESULTS_PATH, "a", encoding="utf-8"
    ) as out:
        for line in ops_handle:
            line = line.strip()
            if not line:
                continue
            op = json.loads(line)
            op_id = op.get("op_id")
            if func is None:
                _write(out, {{"op_id": op_id, "error": "function {{}} not found".format(FUNC_NAME)}})
                continue
            args = op.get("args", [])
            kwargs = op.get("kwargs", {{}})
            try:
                result = func(*args, **kwargs)
            except Exception as exc:  # ошибка решения — это данные, а не сбой драйвера
                _write(out, {{"op_id": op_id, "error": "{{}}: {{}}".format(type(exc).__name__, exc)}})
                continue
            _write(out, {{"op_id": op_id, "result": result}})


main()
'''


@dataclass(frozen=True)
class ValidationReport:
    """Результат проверки решения по протоколу JSONL."""

    status: str
    score: float
    total: int
    passed: int
    mismatches: List[Dict[str, Any]] = field(default_factory=list)
    execution: Dict[str, Any] = field(default_factory=dict)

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
            },
        ).to_verify_dict()


def _normalize(value: Any) -> Any:
    """Сравнение по значению: JSON-совместимое представление без зависимости от типа."""
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)
    return value


def run_validated_python(
    code: str,
    ops: Sequence[Mapping[str, Any]],
    oracle: Callable[[Mapping[str, Any]], Any],
    *,
    func_name: str = "solve",
    timeout_s: float = 20.0,
    memory_mb: int = 512,
    max_output_bytes: int = 64 * 1024,
    backend: Optional[str] = None,
    trusted: bool = False,
    allow_process_fallback: bool = False,
) -> ValidationReport:
    """
    Исполняет код модели и проверяет его результаты эталоном на хосте.

    ``ops`` — операции вида ``{"op_id": ..., "args": [...], "kwargs": {...}}``.
    ``oracle`` — доверенная функция, возвращающая ожидаемый результат.
    Эталон не покидает хост: в исполняемую среду уходят только операции.
    """
    if not ops:
        return ValidationReport(
            status=STATUS_INFRA_ERROR,
            score=0.0,
            total=0,
            passed=0,
            execution={"status": "no_operations"},
        )

    ops_payload = "".join(
        json.dumps(dict(op), ensure_ascii=False, default=str) + "\n" for op in ops
    )
    driver = _DRIVER_SOURCE.format(
        func_name=func_name, ops_path=OPS_FILE, results_path=RESULTS_FILE
    )

    outcome: RunOutcome = run_project(
        "python",
        {
            "driver.py": driver,
            "solution.py": code,
            OPS_FILE: ops_payload,
        },
        entry="driver.py",
        timeout_s=timeout_s,
        memory_mb=memory_mb,
        max_output_bytes=max_output_bytes,
        backend=backend,
        trusted=trusted,
        allow_process_fallback=allow_process_fallback,
        collect=[RESULTS_FILE],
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

    # Последняя строка для каждого op_id: строки драйвера идут после кода модели.
    produced: Dict[Any, Dict[str, Any]] = {}
    for line in (outcome.artifacts.get(RESULTS_FILE) or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and "op_id" in payload:
            produced[payload["op_id"]] = payload

    mismatches: List[Dict[str, Any]] = []
    passed = 0
    for op in ops:
        op_id = op.get("op_id")
        expected = oracle(op)
        got = produced.get(op_id)
        if got is None:
            mismatches.append({"op_id": op_id, "error": "нет результата"})
            continue
        if got.get("error") is not None:
            mismatches.append({"op_id": op_id, "error": str(got["error"])[:200]})
            continue
        if _normalize(got.get("result")) != _normalize(expected):
            mismatches.append(
                {
                    "op_id": op_id,
                    "expected": str(expected)[:120],
                    "got": str(got.get("result"))[:120],
                }
            )
            continue
        passed += 1

    total = len(ops)
    score = round(passed / total, 4) if total else 0.0
    if passed == total:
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
    )
