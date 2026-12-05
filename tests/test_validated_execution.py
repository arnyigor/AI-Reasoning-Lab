"""
P1.2: внешний доверенный валидатор, Job Objects и происхождение результатов.
"""

from __future__ import annotations

import json
import sys
import time

import pandas as pd
import pytest

from baselogic.core import isolated_runner
from baselogic.core.isolated_runner import (
    STATUS_OK,
    STATUS_TIMEOUT,
    run_code,
    run_project,
)
from baselogic.core.reporter import Reporter
from baselogic.core.validated_execution import run_validated_python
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
