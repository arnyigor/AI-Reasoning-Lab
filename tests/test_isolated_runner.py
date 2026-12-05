"""
Контрактные тесты изолированного исполнителя (P1).

Проверяют обязательный минимум: успешный и неуспешный запуск, таймаут без
оставшихся процессов, лимиты памяти и вывода, отсутствие компилятора как
проблему окружения, недоступность секретов/файлов/сети, а также пилотную
интеграцию с t_instructions_code.
"""

from __future__ import annotations

import time

import psutil
import pytest

from baselogic.core.generated_case import UNRATED_STATUSES
from baselogic.core.isolated_runner import (
    STATUS_COMPILE_ERROR,
    STATUS_COMPILER_MISSING,
    STATUS_MEMORY_LIMIT,
    STATUS_OK,
    STATUS_OUTPUT_LIMIT,
    STATUS_RUNTIME_ERROR,
    STATUS_TIMEOUT,
    RunOutcome,
    run_code,
)
from baselogic.core.preflight import language_ready
from baselogic.tests.plugins import t_instructions_code as plugin

# --- 1. корректная и некорректная программа ----------------------------------


def test_correct_python_program_runs():
    outcome = run_code("python", "value = 40 + 2", test_code="assert value == 42")
    assert outcome.status == STATUS_OK, outcome.to_dict()
    assert outcome.exit_code == 0


def test_correct_javascript_program_runs():
    if not language_ready("javascript"):
        pytest.skip("node не установлен")
    outcome = run_code("javascript", "const v = 40 + 2;", test_code="if (v !== 42) throw new Error('bad');")
    assert outcome.status == STATUS_OK, outcome.to_dict()


def test_correct_typescript_program_runs():
    if not language_ready("typescript"):
        pytest.skip("tsc/node не установлены")
    outcome = run_code("typescript", "const v: number = 40 + 2;", test_code="if (v !== 42) throw new Error('bad');")
    assert outcome.status == STATUS_OK, outcome.to_dict()


def test_incorrect_program_is_rejected():
    outcome = run_code("python", "value = 41", test_code="assert value == 42")
    assert outcome.status == STATUS_RUNTIME_ERROR
    assert "AssertionError" in outcome.stderr


def test_syntax_error_is_reported_as_compile_error():
    outcome = run_code("python", "def broken(:")
    assert outcome.status == STATUS_COMPILE_ERROR
    assert outcome.status != STATUS_OK


def test_incorrect_typescript_is_rejected_as_compile_error():
    if not language_ready("typescript"):
        pytest.skip("tsc/node не установлены")
    outcome = run_code("typescript", "const v: string = 42;")
    assert outcome.status == STATUS_COMPILE_ERROR


# --- 2. таймаут и осиротевшие процессы ---------------------------------------

_CHILD_MARKER = "bc-iot-orphan-marker-9137"


def _processes_with_marker(marker: str) -> list[int]:
    found = []
    for proc in psutil.process_iter(["pid", "cmdline"]):
        try:
            cmdline = " ".join(proc.info.get("cmdline") or [])
        except psutil.Error:
            continue
        if marker in cmdline:
            found.append(proc.info["pid"])
    return found


def test_infinite_loop_is_killed_on_timeout():
    started = time.monotonic()
    outcome = run_code("python", "while True:\n    pass", timeout_s=1.0)
    elapsed = time.monotonic() - started
    assert outcome.status == STATUS_TIMEOUT, outcome.to_dict()
    assert elapsed < 15, f"таймаут не сработал вовремя: {elapsed:.1f}s"


def test_child_processes_do_not_survive_timeout():
    code = (
        "import subprocess, sys\n"
        f"subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)  # {_CHILD_MARKER}'])\n"
        "while True:\n"
        "    pass\n"
    )
    outcome = run_code("python", code, timeout_s=1.5)
    assert outcome.status == STATUS_TIMEOUT, outcome.to_dict()

    for _ in range(50):  # даём ОС время снять процессы
        if not _processes_with_marker(_CHILD_MARKER):
            break
        time.sleep(0.1)
    leftover = _processes_with_marker(_CHILD_MARKER)
    for pid in leftover:
        psutil.Process(pid).kill()
    assert leftover == [], f"остались дочерние процессы: {leftover}"


# --- 3. лимиты памяти и вывода -----------------------------------------------


def test_memory_limit_is_enforced():
    outcome = run_code("python", "block = bytearray(400 * 1024 * 1024)", memory_mb=128, timeout_s=15)
    assert outcome.status == STATUS_MEMORY_LIMIT, outcome.to_dict()
    assert outcome.status != STATUS_OK


def test_output_limit_is_enforced():
    code = "for _ in range(200000):\n    print('x' * 64)\n"
    outcome = run_code("python", code, max_output_bytes=4096, timeout_s=15)
    assert outcome.status == STATUS_OUTPUT_LIMIT, outcome.to_dict()
    assert outcome.truncated is True
    assert len(outcome.stdout.encode("utf-8")) <= 4096


# --- 4. отсутствие компилятора — не ошибка модели ----------------------------


@pytest.mark.skipif(language_ready("kotlin"), reason="kotlinc установлен, сценарий недоступен")
def test_missing_compiler_is_environment_problem():
    outcome = run_code("kotlin", "fun main() { println(42) }")
    assert outcome.status == STATUS_COMPILER_MISSING
    assert outcome.status != STATUS_OK
    assert outcome.is_environment_problem() is True


def test_unsupported_language_is_setup_error_not_success():
    outcome = run_code("ruby", "puts 42")
    assert outcome.status != STATUS_OK
    assert outcome.is_environment_problem() is True


def test_plugin_maps_environment_problem_to_infra_error(monkeypatch):
    class _Generator:
        pass

    generator = plugin.CombatCodeAgentTestGenerator("t_instructions_code")
    task = next(t for t in generator.tasks if t.task_id == "python_fix_race_condition")
    code_block = "```python\nimport asyncio\nimport time\nclass RateLimiter:\n    pass\n```"

    def fake_run_code(*args, **kwargs) -> RunOutcome:
        return RunOutcome(status=STATUS_COMPILER_MISSING, message="нет python")

    monkeypatch.setattr(plugin, "run_code", fake_run_code)
    monkeypatch.setattr(generator, "_verify_structure", lambda code, task: {"errors": [], "warnings": []})
    monkeypatch.setattr(generator, "_flexible_search", lambda code, needle: True)

    result = generator.verify(code_block, {"task": task})
    assert result["status"] in UNRATED_STATUSES
    assert result["is_correct"] is False
    assert result["details"]["level"] == "execution"


# --- 5. изоляция окружения --------------------------------------------------

_SECRET_VAR = "BC_SANDBOX_SECRET_PROBE"


def test_environment_secrets_are_not_visible(monkeypatch):
    monkeypatch.setenv(_SECRET_VAR, "top-secret-value")
    code = (
        "import os, sys\n"
        f"visible = {_SECRET_VAR!r} in os.environ\n"
        "print('visible' if visible else 'hidden')\n"
        "sys.exit(1 if visible else 0)\n"
    )
    outcome = run_code("python", code)
    assert outcome.status == STATUS_OK, outcome.to_dict()
    assert outcome.stdout.strip() == "hidden"


def test_files_outside_workdir_are_not_readable():
    outside = str(plugin.__file__)  # любой реальный файл вне рабочего каталога
    outcome = run_code("python", f"print(open({outside!r}).read()[:10])")
    assert outcome.status == STATUS_RUNTIME_ERROR
    assert "PermissionError" in outcome.stderr


def test_network_access_is_blocked():
    outcome = run_code(
        "python",
        "import socket\nsocket.create_connection(('1.1.1.1', 80), timeout=1)",
        timeout_s=15,
    )
    assert outcome.status == STATUS_RUNTIME_ERROR
    assert "PermissionError" in outcome.stderr


def test_workdir_is_writable_and_tempdir_exists():
    code = (
        "import os, tempfile\n"
        "open('local.txt', 'w').write('ok')\n"
        "assert open('local.txt').read() == 'ok'\n"
        "assert os.path.isdir(tempfile.gettempdir())\n"
    )
    outcome = run_code("python", code)
    assert outcome.status == STATUS_OK, outcome.to_dict()
