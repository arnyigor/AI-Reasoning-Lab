"""
P1.1: безопасный backend, целостность вердикта, многофайловые проекты, Kotlin.

Проверки, требующие контейнера (docker/podman), помечены skip с явной причиной:
на машине без контейнерного рантайма они не подтверждены и не выдумываются.
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from baselogic.core.execution_backends import (
    BACKEND_CONTAINER,
    BACKEND_PROCESS,
    IsolationUnavailable,
    probe_container,
    probe_process,
    process_fallback_allowed,
    select_backend,
)
from baselogic.core.isolated_runner import (
    STATUS_COMPILE_ERROR,
    STATUS_CPU_LIMIT,
    STATUS_ISOLATION_UNAVAILABLE,
    STATUS_MEMORY_LIMIT,
    STATUS_OK,
    STATUS_OUTPUT_LIMIT,
    STATUS_PROCESS_LIMIT,
    STATUS_RUNTIME_ERROR,
    STATUS_SETUP_ERROR,
    STATUS_TESTS_NOT_COMPLETED,
    STATUS_TIMEOUT,
    run_code,
    run_project,
)
from baselogic.core.reporter import Reporter
from baselogic.tests.t03_code_gen import CodeGenTestGenerator
from tests.test_verifier_regressions import _RACE_FIXED

PROCESS = {"backend": BACKEND_PROCESS, "trusted": True}
CONTAINER = probe_container()
requires_container = pytest.mark.skipif(
    not CONTAINER.available,
    reason=f"контейнерный backend недоступен: {CONTAINER.reason}",
)


# --- 1. fail-closed: недоверенный код без изоляции не запускается --------------


def test_untrusted_code_without_backend_fails_closed(monkeypatch):
    monkeypatch.delenv("BC_ALLOW_UNSAFE_EXECUTION", raising=False)
    outcome = run_code("python", "print('must not run')")
    assert outcome.status == STATUS_ISOLATION_UNAVAILABLE
    assert outcome.is_environment_problem() is True
    assert "must not run" not in outcome.stdout


def test_process_backend_requires_explicit_opt_in(monkeypatch):
    monkeypatch.delenv("BC_ALLOW_UNSAFE_EXECUTION", raising=False)
    outcome = run_code("python", "print(1)", backend=BACKEND_PROCESS)
    assert outcome.status == STATUS_ISOLATION_UNAVAILABLE


def test_process_backend_allowed_only_via_opt_in(monkeypatch):
    monkeypatch.setenv("BC_ALLOW_UNSAFE_EXECUTION", "1")
    assert process_fallback_allowed() is True
    outcome = run_code("python", "print('ran')")
    assert outcome.status == STATUS_OK
    assert outcome.backend == BACKEND_PROCESS
    assert outcome.stdout.strip() == "ran"


def test_trusted_code_may_use_process_backend(monkeypatch):
    monkeypatch.delenv("BC_ALLOW_UNSAFE_EXECUTION", raising=False)
    outcome = run_code("python", "print('trusted')", trusted=True)
    assert outcome.status == STATUS_OK
    assert outcome.backend == BACKEND_PROCESS


def test_select_backend_reports_reason_when_no_isolation(monkeypatch):
    monkeypatch.delenv("BC_ALLOW_UNSAFE_EXECUTION", raising=False)
    with pytest.raises(IsolationUnavailable):
        select_backend("python")
    assert probe_process().trusted_only is True


# --- 2. контейнерный backend --------------------------------------------------


@requires_container
def test_container_backend_runs_correct_program():
    outcome = run_code(
        "python",
        "value = 40 + 2",
        test_code="assert value == 42",
        backend=BACKEND_CONTAINER,
    )
    assert outcome.status == STATUS_OK, outcome.to_dict()
    assert outcome.backend == BACKEND_CONTAINER


@requires_container
def test_container_backend_has_no_network():
    outcome = run_code(
        "python",
        "import socket\nsocket.create_connection(('1.1.1.1', 80), timeout=2)",
        backend=BACKEND_CONTAINER,
    )
    assert outcome.status == STATUS_RUNTIME_ERROR


def test_container_absent_is_environment_problem_not_model_error():
    if CONTAINER.available:
        pytest.skip("контейнерный backend доступен")
    outcome = run_code("python", "print(1)", backend=BACKEND_CONTAINER)
    assert outcome.status == STATUS_ISOLATION_UNAVAILABLE
    assert outcome.is_environment_problem() is True
    assert "docker" in (outcome.message or "").lower() or "podman" in (outcome.message or "").lower()


# --- 3. целостность вердикта --------------------------------------------------


@pytest.mark.parametrize(
    "code, expected",
    [
        ("import sys\nsys.exit(0)\n", STATUS_TESTS_NOT_COMPLETED),
        ("import os\nos._exit(0)\n", STATUS_TESTS_NOT_COMPLETED),
    ],
)
def test_model_cannot_forge_success(code, expected):
    outcome = run_code("python", code, test_code="assert True", **PROCESS)
    assert outcome.status == expected, outcome.to_dict()
    assert outcome.is_ok() is False


def test_fake_success_text_does_not_help_failing_tests():
    outcome = run_code(
        "python", "print('ALL TESTS PASSED')\n", test_code="assert 1 == 2", **PROCESS
    )
    assert outcome.status == STATUS_RUNTIME_ERROR
    assert outcome.is_ok() is False


def test_failing_trusted_test_is_runtime_error():
    outcome = run_code("python", "value = 41", test_code="assert value == 42", **PROCESS)
    assert outcome.status == STATUS_RUNTIME_ERROR
    assert outcome.sentinel_ok is False


def test_sentinel_removed_from_stdout():
    outcome = run_code("python", "print('payload')", test_code="assert True", **PROCESS)
    assert outcome.status == STATUS_OK
    assert outcome.sentinel_ok is True
    assert "BC_TESTS_COMPLETED" not in outcome.stdout
    assert outcome.stdout.strip() == "payload"


def test_javascript_cannot_forge_success():
    outcome = run_code(
        "javascript",
        "console.log('ALL TESTS PASSED'); process.exit(0);",
        test_code="if (1 !== 2) throw new Error('bad');",
        **PROCESS,
    )
    assert outcome.status == STATUS_TESTS_NOT_COMPLETED


# --- 4. лимиты ----------------------------------------------------------------


def test_hard_memory_limit():
    outcome = run_code("python", "block = bytearray(400 * 1024 * 1024)", memory_mb=128, **PROCESS)
    assert outcome.status == STATUS_MEMORY_LIMIT
    # Job Object не даёт превысить лимит: пик остаётся в его пределах.
    assert outcome.peak_memory_mb is not None
    assert outcome.peak_memory_mb <= 128


def test_hard_output_limit():
    outcome = run_code(
        "python", "for _ in range(200000): print('x' * 50)", max_output_bytes=4096, **PROCESS
    )
    assert outcome.status == STATUS_OUTPUT_LIMIT
    assert outcome.truncated is True
    assert len(outcome.stdout.encode()) <= 4096


def test_hard_timeout():
    outcome = run_code("python", "while True:\n    pass", timeout_s=1.0, **PROCESS)
    assert outcome.status == STATUS_TIMEOUT
    assert outcome.duration_ms < 5000


def test_hard_process_limit():
    code = (
        "import subprocess, sys, time\n"
        "for _ in range(60):\n"
        "    subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        "time.sleep(30)\n"
    )
    outcome = run_code("python", code, max_processes=8, timeout_s=20, **PROCESS)
    assert outcome.status == STATUS_PROCESS_LIMIT, outcome.to_dict()


def test_hard_cpu_limit():
    outcome = run_code(
        "python", "x = 0\nwhile True:\n    x += 1", timeout_s=30, cpu_limit_s=0.5, **PROCESS
    )
    assert outcome.status == STATUS_CPU_LIMIT, outcome.to_dict()


def test_environment_capsules_secrets(monkeypatch):
    monkeypatch.setenv("BC_SECRET_CANARY", "top-secret-value")
    outcome = run_code(
        "python",
        "import os\nassert 'BC_SECRET_CANARY' not in os.environ\n",
        test_code="assert True",
        **PROCESS,
    )
    assert outcome.status == STATUS_OK
    assert "top-secret-value" not in outcome.stdout


def test_environment_blocks_files_outside_workdir():
    target = Path("pyproject.toml").resolve()
    outcome = run_code("python", f"open({str(target)!r}).read()", **PROCESS)
    assert outcome.status == STATUS_RUNTIME_ERROR
    assert "PermissionError" in outcome.stderr


def test_environment_blocks_network():
    outcome = run_code(
        "python",
        "import socket\nsocket.create_connection(('1.1.1.1', 80), timeout=1)",
        **PROCESS,
    )
    assert outcome.status == STATUS_RUNTIME_ERROR
    assert "sandbox" in outcome.stderr


# --- 5. многофайловые проекты и форматы модулей --------------------------------


def test_multifile_python_project():
    outcome = run_code(
        "python",
        "from helper import add\nvalue = add(40, 2)",
        test_code="assert value == 42",
        files={"helper.py": "def add(a, b):\n    return a + b\n"},
        **PROCESS,
    )
    assert outcome.status == STATUS_OK, outcome.to_dict()


def test_multifile_javascript_esm():
    outcome = run_code(
        "javascript",
        'import { add } from "./helper.mjs";\nconst value = add(40, 2);',
        test_code="if (value !== 42) throw new Error('bad');",
        files={"helper.mjs": "export const add = (a, b) => a + b;\n"},
        module_format="esm",
        **PROCESS,
    )
    assert outcome.status == STATUS_OK, outcome.to_dict()


def test_multifile_javascript_commonjs():
    outcome = run_code(
        "javascript",
        'const { add } = require("./helper.cjs");\nconst value = add(40, 2);',
        test_code="if (value !== 42) throw new Error('bad');",
        files={"helper.cjs": "module.exports.add = (a, b) => a + b;\n"},
        module_format="cjs",
        **PROCESS,
    )
    assert outcome.status == STATUS_OK, outcome.to_dict()


@pytest.mark.parametrize("fmt", ["esm", "cjs"])
def test_typescript_module_formats(fmt):
    outcome = run_code(
        "typescript",
        "const value: number = 40 + 2;",
        test_code="if (value !== 42) throw new Error('bad');",
        module_format=fmt,
        timeout_s=120,
        **PROCESS,
    )
    assert outcome.status == STATUS_OK, outcome.to_dict()


def test_unknown_module_format_is_setup_error():
    outcome = run_code("javascript", "const a = 1;", module_format="amd", **PROCESS)
    assert outcome.status == STATUS_SETUP_ERROR


def test_run_project_entry_point():
    outcome = run_project(
        "python",
        {"main.py": "print('project ok')", "helper.py": "def f():\n    return 1\n"},
        entry="main.py",
        **PROCESS,
    )
    assert outcome.status == STATUS_OK
    assert outcome.stdout.strip() == "project ok"


def test_project_paths_cannot_escape_workdir():
    outcome = run_code(
        "python", "print(1)", files={"../escape.py": "x = 1\n"}, **PROCESS
    )
    assert outcome.status == STATUS_SETUP_ERROR


# --- 6. Kotlin/JVM ------------------------------------------------------------


def test_kotlin_positive_run():
    outcome = run_code(
        "kotlin",
        'fun main() { println("KT " + (40 + 2)) }',
        timeout_s=240,
        **PROCESS,
    )
    assert outcome.status == STATUS_OK, outcome.to_dict()
    assert outcome.stdout.strip() == "KT 42"


def test_kotlin_compile_error():
    outcome = run_code(
        "kotlin",
        'fun main() { val x: Int = "not an int" }',
        timeout_s=240,
        **PROCESS,
    )
    assert outcome.status == STATUS_COMPILE_ERROR
    assert outcome.stderr.strip()


def test_kotlin_multifile_project():
    outcome = run_project(
        "kotlin",
        {
            "Main.kt": 'fun main() { println(Greeter().greeting("KT")) }\n',
            "Greeter.kt": (
                "class Greeter {\n"
                '    fun greeting(name: String): String = "$name " + (40 + 2)\n'
                "}\n"
            ),
        },
        entry="Main.kt",
        timeout_s=300,
        **PROCESS,
    )
    assert outcome.status == STATUS_OK, outcome.to_dict()
    assert outcome.stdout.strip() == "KT 42"


# --- 7. Reporter на смешанном наборе статусов ---------------------------------


def test_reporter_excludes_infra_and_unverified_from_denominator():
    data = pd.DataFrame(
        [
            {"model_name": "m", "test_id": "t", "is_correct": True, "verification_status": "PASS"},
            {"model_name": "m", "test_id": "t", "is_correct": False, "verification_status": "PARTIAL"},
            {"model_name": "m", "test_id": "t", "is_correct": False, "verification_status": "FAIL"},
            {"model_name": "m", "test_id": "t", "is_correct": False, "verification_status": "INFRA_ERROR"},
            {"model_name": "m", "test_id": "t", "is_correct": False, "verification_status": "NOT_VERIFIED"},
            {"model_name": "m", "test_id": "t", "is_correct": True},
        ]
    )
    kept = Reporter._exclude_unrated(data)
    assert len(kept) == 4  # PASS, PARTIAL, FAIL, историческая запись без статуса
    assert set(kept["verification_status"].dropna()) == {"PASS", "PARTIAL", "FAIL"}
    accuracy = kept["is_correct"].mean()
    assert accuracy == pytest.approx(0.5)


def test_reporter_keeps_historical_rows_without_status_column():
    data = pd.DataFrame(
        [
            {"model_name": "m", "test_id": "t", "is_correct": True},
            {"model_name": "m", "test_id": "t", "is_correct": False},
        ]
    )
    assert len(Reporter._exclude_unrated(data)) == 2


def test_reporter_end_to_end_excludes_infra_rows(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    records = [
        {"model_name": "m", "test_id": "t", "is_correct": True, "verification_status": "PASS"},
        {"model_name": "m", "test_id": "t", "is_correct": False, "verification_status": "FAIL"},
        {"model_name": "m", "test_id": "t", "is_correct": False, "verification_status": "INFRA_ERROR"},
        {"model_name": "m", "test_id": "t", "is_correct": False, "verification_status": "NOT_VERIFIED"},
    ]
    (raw / "m_run.json").write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
    loaded = Reporter(raw)._load_all_results()
    assert len(loaded) == 2
    assert set(loaded["verification_status"]) == {"PASS", "FAIL"}


def test_historical_results_are_unchanged():
    """История читается целиком, кроме записей, которые политика исключает сама."""
    raw_dir = Path("results/raw")
    expected = 0
    excluded = 0
    for path in raw_dir.glob("*.json"):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(payload, list):
            continue
        expected += len(payload)
        for record in payload:
            if not isinstance(record, dict):
                continue
            if record.get("verification_status") in {"INFRA_ERROR", "INVALID_CASE", "NOT_VERIFIED"}:
                excluded += 1
            elif record.get("unsafe_execution"):
                excluded += 1
    loaded = Reporter(raw_dir)._load_all_results()
    assert len(loaded) == expected - excluded
    if "verification_status" in loaded.columns:
        assert not loaded["verification_status"].isin(
            {"INFRA_ERROR", "INVALID_CASE", "NOT_VERIFIED"}
        ).any()


# --- 8. t03_code_gen на безопасном исполнителе --------------------------------


def test_t03_fails_closed_without_container(monkeypatch):
    monkeypatch.delenv("BC_ALLOW_UNSAFE_EXECUTION", raising=False)
    gen = CodeGenTestGenerator("t03_code_gen")
    case = gen.generate()
    result = gen.verify(
        "```python\ndef f(x):\n    return x\n```", case["expected_output"]
    )
    assert result["is_correct"] is False
    assert result["status"] == "INFRA_ERROR"
    assert result["details"]["execution_status"] == STATUS_ISOLATION_UNAVAILABLE


def test_pilot_plugin_fails_closed_without_container(monkeypatch):
    from baselogic.tests.plugins.t_instructions_code import CombatCodeAgentTestGenerator

    monkeypatch.delenv("BC_ALLOW_UNSAFE_EXECUTION", raising=False)
    gen = CombatCodeAgentTestGenerator("t_instructions_code")
    task = next(t for t in gen.tasks if t.task_id == "python_fix_race_condition")
    result = gen.verify(_RACE_FIXED, {"task": task})
    assert result["is_correct"] is False
    assert result["status"] == "INFRA_ERROR", result
    assert result["details"]["execution_status"] == STATUS_ISOLATION_UNAVAILABLE


def test_t03_accepts_good_and_rejects_bad_solution(monkeypatch):
    monkeypatch.setenv("BC_ALLOW_UNSAFE_EXECUTION", "1")
    gen = CodeGenTestGenerator("t03_code_gen")
    while True:
        case = gen.generate()
        if case["expected_output"]["function_name"] == "find_max":
            break
    good = "```python\ndef find_max(values):\n    return max(values)\n```"
    assert gen.verify(good, case["expected_output"])["is_correct"] is True
    bad = "```python\ndef find_max(values):\n    return min(values)\n```"
    result = gen.verify(bad, case["expected_output"])
    assert result["is_correct"] is False
    assert result["details"]["execution_status"] == STATUS_RUNTIME_ERROR
