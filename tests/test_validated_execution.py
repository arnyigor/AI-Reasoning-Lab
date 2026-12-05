"""
P1.2: внешний доверенный валидатор, Job Objects и происхождение результатов.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time

import pandas as pd
import psutil
import pytest

from baselogic.core import isolated_runner
from baselogic.core.isolated_runner import (
    STATUS_OK,
    STATUS_TIMEOUT,
    run_code,
    run_project,
)
from baselogic.core.reporter import Reporter
from baselogic.core.validated_execution import run_validated_python, values_equal
from baselogic.core.win_job import IS_SUPPORTED

PROCESS = {"backend": "process", "trusted": True}

OPS = [
    {"op_id": 1, "args": [3, 4]},
    {"op_id": 2, "args": [10, -5]},
    {"op_id": 3, "args": [2, 2]},
]


def sum_oracle(op):
    return op["args"][0] + op["args"][1]


# --- доверенный валидатор ----------------------------------------------------


def test_correct_solution_passes_with_full_score():
    report = run_validated_python("def solve(a, b):\n    return a + b\n", OPS, sum_oracle, **PROCESS)
    assert report.status == "PASS"
    assert report.score == 1.0
    assert report.passed == report.total == 3


def test_partially_wrong_solution_gets_partial_score():
    report = run_validated_python(
        "def solve(a, b):\n    return a + b if b > 0 else a\n", OPS, sum_oracle, **PROCESS
    )
    assert report.status == "PARTIAL"
    assert 0.0 < report.score < 1.0
    assert report.mismatches


def test_wrong_solution_fails():
    report = run_validated_python("def solve(a, b):\n    return a - b\n", OPS, sum_oracle, **PROCESS)
    assert report.status == "FAIL"
    assert report.score == 0.0


def test_exception_inside_solution_is_a_failure_not_a_crash():
    report = run_validated_python(
        "def solve(a, b):\n    raise ValueError('boom')\n", OPS, sum_oracle, **PROCESS
    )
    assert report.status == "FAIL"
    assert "ValueError" in json.dumps(report.mismatches)


def test_missing_function_fails():
    report = run_validated_python(
        "def other(a, b):\n    return a + b\n", OPS, sum_oracle, **PROCESS
    )
    assert report.status == "FAIL"
    assert all("not found" in str(item) for item in report.mismatches)


def test_premature_exit_cannot_fake_results():
    report = run_validated_python("import sys\nsys.exit(0)\n", OPS, sum_oracle, **PROCESS)
    assert report.status == "FAIL"
    assert report.passed == 0


def test_fake_results_file_is_overridden_by_trusted_driver():
    """Строки драйвера дописываются после кода модели: хост берёт последнюю."""
    fake = (
        "import json\n"
        "handle = open('results.jsonl', 'a')\n"
        "handle.write(json.dumps({'op_id': 1, 'result': 7}) + chr(10))\n"
        "handle.write(json.dumps({'op_id': 2, 'result': 5}) + chr(10))\n"
        "handle.close()\n"
        "def solve(a, b):\n"
        "    return a - b\n"
    )
    report = run_validated_python(fake, OPS, sum_oracle, **PROCESS)
    assert report.status == "FAIL"
    # Значения взяты из реального исполнения (a - b), а не из подделанных строк.
    got = {item["op_id"]: item.get("got") for item in report.mismatches}
    assert got[1] == "-1"
    assert got[2] == "15"


def test_validator_is_infra_error_without_isolation(monkeypatch):
    monkeypatch.delenv("BC_ALLOW_UNSAFE_EXECUTION", raising=False)
    report = run_validated_python("def solve(a, b):\n    return a + b\n", OPS, sum_oracle)
    assert report.status == "INFRA_ERROR"
    assert report.score == 0.0


def test_oracle_never_reaches_the_execution_environment(monkeypatch):
    """Ожидаемые значения и вызов oracle не попадают в файлы песочницы."""
    captured = {}
    real_run_project = isolated_runner.run_project

    def spy(language, files, **kwargs):
        captured.update(files)
        return real_run_project(language, files, **kwargs)

    monkeypatch.setattr("baselogic.core.validated_execution.run_project", spy)
    report = run_validated_python("def solve(a, b):\n    return a + b\n", OPS, sum_oracle, **PROCESS)
    assert report.status == "PASS"

    sent = "\n".join(captured.values())
    assert "ops.jsonl" in captured
    assert "def solve" not in sent.replace(captured["solution.py"], "")
    # Ожидаемых сумм (7, 5, 0) в отправленных данных нет ни как oracle, ни как map.
    assert "oracle" not in sent
    assert json.dumps({"op_id": 1, "expected": 7}) not in sent


def test_validator_result_is_compatible_with_runner_contract():
    report = run_validated_python(
        "def solve(a, b):\n    return a + b\n",
        OPS,
        sum_oracle,
        backend="process",
        allow_process_fallback=True,
    )
    payload = report.to_verify_dict()
    assert payload["is_correct"] is True
    assert payload["status"] == "PASS"
    assert payload["score"] == 1.0
    assert payload["execution_backend"] == "process"
    assert payload["unsafe_execution"] is True
    assert payload["details"]["validator"] == "jsonl_reference"


# --- Job Objects: жёсткие лимиты и отсутствие гонки ---------------------------


@pytest.mark.skipif(not IS_SUPPORTED, reason="Job Objects доступны только на Windows")
def test_memory_limit_is_enforced_by_job_object():
    outcome = run_code("python", "block = bytearray(400 * 1024 * 1024)", memory_mb=128, **PROCESS)
    assert outcome.status == isolated_runner.STATUS_MEMORY_LIMIT
    assert outcome.peak_memory_mb is not None
    assert outcome.peak_memory_mb <= 128


@pytest.mark.skipif(not IS_SUPPORTED, reason="Job Objects доступны только на Windows")
def test_process_spawned_immediately_is_already_inside_the_job():
    """
    Гонка исключена: процесс создаётся приостановленным и попадает в job до
    первого исполнения, поэтому даже мгновенно порождённый потомок ограничен.
    """
    import psutil

    marker = f"bc-race-{time.time_ns()}"
    code = (
        "import subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)  # {marker}'])\n"
        "time.sleep(60)\n"
    )
    outcome = run_code("python", code, timeout_s=1.0, max_processes=16, **PROCESS)
    assert outcome.status == STATUS_TIMEOUT

    time.sleep(0.5)
    leftovers = []
    for proc in psutil.process_iter(["cmdline"]):
        try:
            if marker in " ".join(proc.info.get("cmdline") or []):
                leftovers.append(proc.pid)
        except (psutil.Error, TypeError):
            continue
    assert leftovers == [], f"осиротевшие процессы: {leftovers}"


@pytest.mark.skipif(not IS_SUPPORTED, reason="Job Objects доступны только на Windows")
def test_hard_process_limit_uses_job_backstop():
    code = (
        "import subprocess, sys\n"
        "for _ in range(60):\n"
        "    subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        "import time; time.sleep(30)\n"
    )
    outcome = run_code("python", code, timeout_s=20.0, max_processes=8, **PROCESS)
    assert outcome.status == isolated_runner.STATUS_PROCESS_LIMIT


# --- происхождение результатов ------------------------------------------------


def test_outcome_records_backend_and_isolation():
    trusted = run_code("python", "print(1)", **PROCESS)
    assert trusted.backend == "process"
    assert trusted.isolation in {"job-object", "process-guard"}
    if IS_SUPPORTED:
        assert trusted.isolation == "job-object"
    assert trusted.unsafe is False

    no_guard = run_code("python", "print(1)", backend="process", allow_process_fallback=True)
    assert no_guard.status == STATUS_OK
    assert no_guard.unsafe is True


def test_reporter_excludes_unsafe_execution_rows():
    data = pd.DataFrame(
        [
            {"model_name": "m", "test_id": "t", "is_correct": True, "verification_status": "PASS"},
            {
                "model_name": "m",
                "test_id": "t",
                "is_correct": True,
                "verification_status": "PASS",
                "unsafe_execution": True,
            },
            {"model_name": "m", "test_id": "t", "is_correct": False, "verification_status": "FAIL"},
        ]
    )
    kept = Reporter._exclude_unrated(data)
    assert len(kept) == 2
    assert "unsafe_execution" not in kept.columns or not kept.get("unsafe_execution", pd.Series()).any()


def test_multi_file_project_artifacts_are_collected():
    outcome = run_project(
        "python",
        {
            "writer.py": (
                "from helpers import format_value\n"
                "open('out.txt', 'w').write(format_value(42))\n"
            ),
            "helpers.py": "def format_value(value):\n    return 'v=' + str(value)\n",
        },
        entry="writer.py",
        collect=["out.txt"],
        **PROCESS,
    )
    assert outcome.status == STATUS_OK
    assert outcome.artifacts["out.txt"] == "v=42"


def test_rating_switch_includes_native_rows_explicitly(monkeypatch):
    data = pd.DataFrame(
        [
            {"model_name": "m", "test_id": "t", "is_correct": True, "verification_status": "PASS"},
            {
                "model_name": "m",
                "test_id": "t",
                "is_correct": True,
                "verification_status": "PASS",
                "unsafe_execution": True,
            },
        ]
    )
    assert len(Reporter._exclude_unrated(data)) == 1
    monkeypatch.setenv("BC_RATING_INCLUDE_NATIVE", "1")
    assert len(Reporter._exclude_unrated(data)) == 2


def test_default_entry_does_not_raise_with_preset_files():
    """Регрессия: _default_entry вызывался без module_format."""
    outcome = run_project(
        "javascript",
        {"main.mjs": "console.log('ok')"},
        module_format="esm",
        **PROCESS,
    )
    assert outcome.status == STATUS_OK
    assert outcome.stdout.strip() == "ok"


# --- Фаза 1 P2.1: регрессии на локальные исправления -------------------------

def _code(*lines: str) -> str:
    """Собирает исходник без экранирования переводов строк."""
    return chr(10).join(lines) + chr(10)


def test_winapi_prototypes_are_declared():
    """ctypes не должен угадывать типы HANDLE/указателей."""
    from baselogic.core import win_job

    if not win_job.IS_SUPPORTED:
        pytest.skip("Windows-only")
    assert win_job._kernel32.AssignProcessToJobObject.argtypes is not None
    assert win_job._kernel32.SetInformationJobObject.argtypes is not None
    assert win_job._kernel32.QueryInformationJobObject.argtypes is not None
    assert win_job._ntdll.NtResumeProcess.argtypes is not None


def test_suspended_process_is_cleaned_up_when_assign_fails(monkeypatch):
    """Если присоединение к job не удалось, приостановленный процесс убивается."""
    from baselogic.core import win_job

    if not win_job.IS_SUPPORTED:
        pytest.skip("Windows-only")

    def broken_assign(self, handle):
        raise win_job.JobError("assign сломан")

    monkeypatch.setattr(win_job.ProcessJob, "assign", broken_assign)
    before = {proc.pid for proc in psutil.process_iter()}
    with pytest.raises(win_job.JobError):
        win_job.popen_in_job(
            [sys.executable, "-c", "import time; time.sleep(30)  # marker-bc-leak"],
            win_job.JobLimits(memory_mb=128, max_processes=4),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    time.sleep(0.4)
    leaked = []
    for pid in {proc.pid for proc in psutil.process_iter()} - before:
        try:
            cmdline = " ".join(psutil.Process(pid).cmdline())
        except psutil.Error:
            continue
        if "marker-bc-leak" in cmdline:
            leaked.append(pid)
    assert leaked == []


@pytest.mark.parametrize(
    "left, right",
    [
        (True, 1),
        (1, 1.0),
        (0, False),
        (None, 0),
        ([1], [True]),
        ({"a": 1}, {"a": 1.0}),
        ("1", 1),
    ],
)
def test_type_strict_comparison(left, right):
    equal, _reason = values_equal(left, right)
    assert equal is False, f"{left!r} и {right!r} не должны считаться равными"


def test_equal_values_of_same_type_are_accepted():
    assert values_equal(2, 2)[0] is True
    assert values_equal("ok", "ok")[0] is True
    assert values_equal([1, "a"], [1, "a"])[0] is True
    assert values_equal({"a": 1}, {"a": 1})[0] is True


def test_missing_result_is_not_none():
    """Отсутствующий результат не должен совпадать с ожидаемым None."""
    ops = [{"op_id": 1, "args": ["nothing"]}]
    returns_none = _code("def solve(command):", "    return None")
    report = run_validated_python(returns_none, ops, lambda op: None, trusted=True)
    assert report.status == "PASS"  # None — настоящее значение

    exits_early = _code("def solve(command):", "    import sys", "    sys.exit(0)")
    report_missing = run_validated_python(exits_early, ops, lambda op: None, trusted=True)
    assert report_missing.status == "FAIL"


def test_duplicate_unknown_and_invalid_op_ids_are_reported():
    ops = [{"op_id": 1, "args": [1]}, {"op_id": 2, "args": [2]}]
    code = _code(
        "import json",
        "f = open('results.jsonl', 'a')",
        "f.write(json.dumps({'op_id': 77, 'result': 0}) + chr(10))",
        "f.write('not json' + chr(10))",
        "f.write(json.dumps({'op_id': 1, 'result': 999}) + chr(10))",
        "f.close()",
        "def solve(x):",
        "    return x",
    )
    report = run_validated_python(code, ops, lambda op: op["args"][0], trusted=True)
    anomalies = report.diagnostics["anomalies"]
    assert anomalies["unknown_op_ids"] == [77]
    assert anomalies["invalid_lines"]
    # подделанная строка для op_id=1 перекрыта реальным результатом драйвера
    assert report.status == "PASS"
    assert report.score == 1.0


def test_no_pass_when_execution_terminates_abnormally():
    ops = [{"op_id": i, "args": [i]} for i in range(3)]
    code = _code(
        "def solve(x):",
        "    return x",
        "import os",
        "os._exit(0)",
    )
    report = run_validated_python(code, ops, lambda op: op["args"][0], trusted=True)
    assert report.status != "PASS"
    assert report.score < 1.0


def test_artifacts_are_size_limited():
    big = "x" * (isolated_runner.MAX_ARTIFACT_BYTES + 1000)
    outcome = run_project(
        "python",
        {"writer.py": "open('out.txt','w').write('x' * 400000)"},
        entry="writer.py",
        trusted=True,
        collect=["out.txt"],
    )
    assert outcome.status == isolated_runner.STATUS_OK
    collected = outcome.artifacts["out.txt"]
    assert len(collected) <= isolated_runner.MAX_ARTIFACT_BYTES + len("<truncated>")
    assert collected.endswith("<truncated>")


def test_oracle_error_is_invalid_case_not_model_failure():
    ops = [{"op_id": 1, "args": ["x"]}]

    def broken_oracle(op):
        raise RuntimeError("эталон упал")

    report = run_validated_python(
        _code("def solve(command):", "    return command"), ops, broken_oracle, trusted=True
    )
    assert report.status == "INVALID_CASE"
    assert "эталон" in report.diagnostics["oracle_error"]
