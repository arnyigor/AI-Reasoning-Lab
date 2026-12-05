"""
Изолированный запуск недоверенного кода (ответов моделей).

Что обеспечивается:
  * отдельный временный рабочий каталог на каждый запуск;
  * очищенное окружение (без секретов, без PYTHONPATH, HOME/TEMP — в рабочий каталог);
  * отдельный процесс с жёстким лимитом времени, памяти и объёма вывода;
  * гарантированное убийство всего дерева процессов при любом лимите.

Чего НЕ обеспечивается:
  * subprocess — не песочница безопасности. Файловая система и сеть не
    изолируются на уровне ОС. Для Python включён best-effort guard
    (запрет путей вне рабочего каталога и создание сокетов), который
    обходится кодом с доступом к ctypes/os.system. Для Node/TS/Kotlin
    такого guard нет вообще.

Статусы отделяют ошибку модели от ошибки окружения: отсутствие компилятора —
COMPILER_MISSING, а не провал модели.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import psutil

STATUS_OK = "OK"
STATUS_COMPILE_ERROR = "COMPILE_ERROR"
STATUS_RUNTIME_ERROR = "RUNTIME_ERROR"
STATUS_TIMEOUT = "TIMEOUT"
STATUS_MEMORY_LIMIT = "MEMORY_LIMIT"
STATUS_OUTPUT_LIMIT = "OUTPUT_LIMIT"
STATUS_COMPILER_MISSING = "COMPILER_MISSING"
STATUS_SETUP_ERROR = "SETUP_ERROR"

#: Статусы, означающие "виновата не модель"
ENVIRONMENT_STATUSES = frozenset({STATUS_COMPILER_MISSING, STATUS_SETUP_ERROR})

DEFAULT_TIMEOUT_S = 10.0
DEFAULT_MEMORY_MB = 512
DEFAULT_MAX_OUTPUT_BYTES = 64 * 1024
_POLL_INTERVAL_S = 0.02

#: Best-effort guard для Python: запрет открытия путей вне рабочего каталога
#: и создание сетевых сокетов. Не является границей безопасности.
_PYTHON_GUARD = '''
import builtins as _builtins, io as _io, os as _os, socket as _socket

_ROOT = _os.path.realpath(_os.getcwd())
_MSG = "sandbox: доступ за пределы рабочего каталога запрещён"


def _inside(path):
    try:
        real = _os.path.realpath(_os.fspath(path))
    except TypeError:
        return True
    return real == _ROOT or real.startswith(_ROOT + _os.sep)


def _guard(original, kind):
    def wrapper(target=None, *args, **kwargs):
        if isinstance(target, int):
            return original(target, *args, **kwargs)
        if not _inside(target):
            raise PermissionError("%s: %r (%s)" % (_MSG, target, kind))
        return original(target, *args, **kwargs)
    return wrapper


_open, _os_open = _io.open, _os.open
_io.open = _builtins.open = _guard(_open, "open")
_os.open = _guard(_os_open, "os.open")


def _is_loopback(address):
    # AF_UNIX: путь строкой/байтами
    if isinstance(address, (str, bytes)):
        return True
    if not isinstance(address, tuple) or not address:
        return False
    host = str(address[0])
    return host in ("127.0.0.1", "::1", "localhost") or host.startswith("127.")


_NET_MSG = "sandbox: сетевой доступ разрешён только на loopback"


class _GuardedSocket(_socket.socket):
    # Наследник, а не функция: ssl/asyncio наследуются от socket.socket,
    # а self-pipe цикла событий на Windows использует socketpair.

    def connect(self, address, *args, **kwargs):
        if not _is_loopback(address):
            raise PermissionError("%s: %r" % (_NET_MSG, address))
        return super().connect(address, *args, **kwargs)

    def connect_ex(self, address, *args, **kwargs):
        if not _is_loopback(address):
            raise PermissionError("%s: %r" % (_NET_MSG, address))
        return super().connect_ex(address, *args, **kwargs)

    def bind(self, address, *args, **kwargs):
        if not _is_loopback(address):
            raise PermissionError("%s: bind %r" % (_NET_MSG, address))
        return super().bind(address, *args, **kwargs)

    def sendto(self, data, *args):
        address = args[-1] if args else None
        if isinstance(address, tuple) and not _is_loopback(address):
            raise PermissionError("%s: %r" % (_NET_MSG, address))
        return super().sendto(data, *args)


_create_connection = _socket.create_connection


def _guarded_create_connection(address, *args, **kwargs):
    if not _is_loopback(address):
        raise PermissionError("%s: %r" % (_NET_MSG, address))
    return _create_connection(address, *args, **kwargs)


_socket.socket = _GuardedSocket
_socket.create_connection = _guarded_create_connection
'''


@dataclass(frozen=True)
class RunOutcome:
    """Результат одного запуска кода."""

    status: str
    exit_code: Optional[int] = None
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = 0
    peak_memory_mb: Optional[float] = None
    truncated: bool = False
    message: str = ""
    command: List[str] = field(default_factory=list)

    def is_ok(self) -> bool:
        return self.status == STATUS_OK

    def is_environment_problem(self) -> bool:
        return self.status in ENVIRONMENT_STATUSES

    def to_dict(self) -> Dict[str, object]:
        return {
            "status": self.status,
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "duration_ms": self.duration_ms,
            "peak_memory_mb": self.peak_memory_mb,
            "truncated": self.truncated,
            "message": self.message,
            "command": self.command,
        }


class _StreamPump(threading.Thread):
    """Читает поток процесса, обрезая вывод по лимиту."""

    def __init__(self, stream, limit: int, on_overflow):
        super().__init__(daemon=True)
        self._stream = stream
        self._limit = limit
        self._on_overflow = on_overflow
        self.buffer = bytearray()
        self.overflow = False

    def run(self) -> None:
        try:
            while True:
                chunk = self._stream.read(8192)
                if not chunk:
                    break
                if len(self.buffer) + len(chunk) > self._limit:
                    self.buffer += chunk[: max(0, self._limit - len(self.buffer))]
                    self.overflow = True
                    self._on_overflow()
                    break
                self.buffer += chunk
        except Exception:  # поток закрыт при убийстве процесса
            pass
        finally:
            try:
                self._stream.close()
            except Exception:
                pass


def _scrubbed_env(workdir: str) -> Dict[str, str]:
    """
    Минимальное окружение: без секретов и без путей проекта.

    Windows-специфичные системные переменные нужны рантаймам (node без
    SYSTEMROOT падает на инициализации CSPRNG). Берём только безопасный
    минимум, APPDATA/LOCALAPPDATA намеренно не прокидываются.
    """
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": workdir,
        "USERPROFILE": workdir,
        "TMPDIR": workdir,
        "TEMP": workdir,
        "TMP": workdir,
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONHASHSEED": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
        "NO_COLOR": "1",
    }
    for name in (
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "PROCESSOR_ARCHITECTURE",
        "NUMBER_OF_PROCESSORS",
    ):
        value = os.environ.get(name)
        if value:
            env[name] = value
    return env


def _tree_memory_mb(pid: int) -> float:
    try:
        root = psutil.Process(pid)
        total = root.memory_info().rss
        for child in root.children(recursive=True):
            try:
                total += child.memory_info().rss
            except psutil.Error:
                continue
        return total / (1024 * 1024)
    except psutil.Error:
        return 0.0


def _kill_tree(proc: subprocess.Popen) -> None:
    """Убивает процесс и всех его потомков."""
    try:
        parent = psutil.Process(proc.pid)
        children = parent.children(recursive=True)
    except psutil.Error:
        parent, children = None, []
    for child in children:
        try:
            child.kill()
        except psutil.Error:
            pass
    if parent is not None:
        try:
            parent.kill()
        except psutil.Error:
            pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _run_process(
    command: List[str],
    workdir: str,
    *,
    timeout_s: float,
    memory_mb: int,
    max_output_bytes: int,
) -> RunOutcome:
    popen_kwargs = {
        "cwd": workdir,
        "env": _scrubbed_env(workdir),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = (
            subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        )
    else:
        popen_kwargs["start_new_session"] = True

    started = time.monotonic()
    try:
        proc = subprocess.Popen(command, **popen_kwargs)
    except FileNotFoundError as exc:
        return RunOutcome(
            status=STATUS_COMPILER_MISSING,
            message=f"инструмент не найден: {command[0]} ({exc})",
            command=command,
        )
    except OSError as exc:
        return RunOutcome(
            status=STATUS_SETUP_ERROR,
            message=f"не удалось запустить {command[0]}: {exc}",
            command=command,
        )

    limit_reason: Dict[str, Optional[str]] = {"value": None}

    def trigger(reason: str) -> None:
        if limit_reason["value"] is None:
            limit_reason["value"] = reason
        _kill_tree(proc)

    stdout_pump = _StreamPump(proc.stdout, max_output_bytes, lambda: trigger(STATUS_OUTPUT_LIMIT))
    stderr_pump = _StreamPump(proc.stderr, max_output_bytes, lambda: trigger(STATUS_OUTPUT_LIMIT))
    stdout_pump.start()
    stderr_pump.start()

    deadline = started + timeout_s
    peak_mb = 0.0
    while True:
        if proc.poll() is not None:
            break
        peak_mb = max(peak_mb, _tree_memory_mb(proc.pid))
        if peak_mb > memory_mb:
            trigger(STATUS_MEMORY_LIMIT)
            break
        if time.monotonic() > deadline:
            trigger(STATUS_TIMEOUT)
            break
        time.sleep(_POLL_INTERVAL_S)

    try:
        exit_code = proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        exit_code = proc.poll()

    stdout_pump.join(timeout=5)
    stderr_pump.join(timeout=5)
    duration_ms = int((time.monotonic() - started) * 1000)
    peak_mb = max(peak_mb, _tree_memory_mb(proc.pid))

    if limit_reason["value"]:
        status = limit_reason["value"]
    elif exit_code == 0:
        status = STATUS_OK
    else:
        status = STATUS_RUNTIME_ERROR

    return RunOutcome(
        status=status,
        exit_code=exit_code,
        stdout=stdout_pump.buffer.decode("utf-8", "replace"),
        stderr=stderr_pump.buffer.decode("utf-8", "replace"),
        duration_ms=duration_ms,
        peak_memory_mb=round(peak_mb, 2),
        truncated=stdout_pump.overflow or stderr_pump.overflow,
        command=command,
    )


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


def _tail(outcome: RunOutcome, limit: int = 400) -> str:
    text = (outcome.stderr or outcome.stdout or outcome.message or "").strip()
    return text[-limit:]


def _with_status(outcome: RunOutcome, status: str, message: str) -> RunOutcome:
    return RunOutcome(
        status=status,
        exit_code=outcome.exit_code,
        stdout=outcome.stdout,
        stderr=outcome.stderr,
        duration_ms=outcome.duration_ms,
        peak_memory_mb=outcome.peak_memory_mb,
        truncated=outcome.truncated,
        message=message,
        command=outcome.command,
    )


def run_code(
    language: str,
    code: str,
    *,
    test_code: str = "",
    preamble: str = "",
    timeout_s: float = DEFAULT_TIMEOUT_S,
    memory_mb: int = DEFAULT_MEMORY_MB,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
) -> RunOutcome:
    """Запускает код модели в изолированном процессе и возвращает RunOutcome."""
    language = (language or "").lower()
    workdir = tempfile.mkdtemp(prefix="bc-iot-")
    try:
        if language == "python":
            return _run_python(code, test_code, preamble, workdir, timeout_s, memory_mb, max_output_bytes)
        if language == "javascript":
            return _run_node(code, test_code, preamble, workdir, timeout_s, memory_mb, max_output_bytes)
        if language == "typescript":
            return _run_typescript(code, test_code, preamble, workdir, timeout_s, memory_mb, max_output_bytes)
        if language == "kotlin":
            return _run_kotlin(code, test_code, preamble, workdir, timeout_s, memory_mb, max_output_bytes)
        return RunOutcome(
            status=STATUS_SETUP_ERROR,
            message=f"язык не поддерживается исполнителем: {language!r}",
        )
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _run_python(code, test_code, preamble, workdir, timeout_s, memory_mb, max_output_bytes) -> RunOutcome:
    source = "\n".join(part for part in (_PYTHON_GUARD, preamble, code, "\n# === TESTS ===", test_code) if part)
    _write(Path(workdir) / "main.py", source)

    # Синтаксис проверяется отдельным шагом, чтобы отличие синтаксической
    # ошибки от падения в рантайме было видно в диагностике.
    syntax_check = _run_process(
        [sys.executable, "-I", "-B", "-c", "import py_compile; py_compile.compile('main.py', doraise=True)"],
        workdir,
        timeout_s=min(timeout_s, 30),
        memory_mb=memory_mb,
        max_output_bytes=max_output_bytes,
    )
    if not syntax_check.is_ok():
        return _with_status(syntax_check, STATUS_COMPILE_ERROR, f"SyntaxError: {_tail(syntax_check)}")

    return _run_process(
        [sys.executable, "-I", "-B", "main.py"],
        workdir,
        timeout_s=timeout_s,
        memory_mb=memory_mb,
        max_output_bytes=max_output_bytes,
    )


def _run_node(code, test_code, preamble, workdir, timeout_s, memory_mb, max_output_bytes) -> RunOutcome:
    source = "\n".join(part for part in (preamble, code, "\n// === TESTS ===", test_code) if part)
    _write(Path(workdir) / "main.mjs", source)
    return _run_process(
        ["node", "main.mjs"],
        workdir,
        timeout_s=timeout_s,
        memory_mb=memory_mb,
        max_output_bytes=max_output_bytes,
    )


def _run_typescript(code, test_code, preamble, workdir, timeout_s, memory_mb, max_output_bytes) -> RunOutcome:
    tsc = shutil.which("tsc")
    if tsc is None or shutil.which("node") is None:
        return RunOutcome(status=STATUS_COMPILER_MISSING, message="tsc/node не найдены")
    source = "\n".join(part for part in (preamble, code, "\n// === TESTS ===", test_code) if part)
    _write(Path(workdir) / "main.ts", source)

    compiled = _run_process(
        [tsc, "--target", "es2020", "--module", "commonjs", "--outDir", "out", "main.ts"],
        workdir,
        timeout_s=min(timeout_s, 60),
        memory_mb=memory_mb,
        max_output_bytes=max_output_bytes,
    )
    if not compiled.is_ok():
        if compiled.status in ENVIRONMENT_STATUSES:
            return compiled
        return _with_status(compiled, STATUS_COMPILE_ERROR, f"tsc: {_tail(compiled)}")

    return _run_process(
        ["node", os.path.join("out", "main.js")],
        workdir,
        timeout_s=timeout_s,
        memory_mb=memory_mb,
        max_output_bytes=max_output_bytes,
    )


def _run_kotlin(code, test_code, preamble, workdir, timeout_s, memory_mb, max_output_bytes) -> RunOutcome:
    kotlinc = shutil.which("kotlinc")
    java = shutil.which("java")
    missing = [name for name, path in (("kotlinc", kotlinc), ("java", java)) if path is None]
    if missing:
        return RunOutcome(
            status=STATUS_COMPILER_MISSING,
            message=f"не найдены: {', '.join(missing)}",
        )

    source = "\n".join(part for part in (preamble, code, test_code) if part)
    _write(Path(workdir) / "Main.kt", source)

    compiled = _run_process(
        [kotlinc, "-include-runtime", "-d", "app.jar", "Main.kt"],
        workdir,
        timeout_s=min(timeout_s, 120),
        memory_mb=max(memory_mb, 1024),
        max_output_bytes=max_output_bytes,
    )
    if not compiled.is_ok():
        if compiled.status in ENVIRONMENT_STATUSES:
            return compiled
        return _with_status(compiled, STATUS_COMPILE_ERROR, f"kotlinc: {_tail(compiled)}")

    return _run_process(
        [java, "-jar", "app.jar"],
        workdir,
        timeout_s=timeout_s,
        memory_mb=memory_mb,
        max_output_bytes=max_output_bytes,
    )
