"""
Изолированный запуск недоверенного кода (ответов моделей).

Публичный контракт (сохранён с P1):
  * ``run_code(language, code, ...) -> RunOutcome``
  * ``RunOutcome`` со статусами ``STATUS_*``, ``is_ok()``, ``is_environment_problem()``,
    ``to_dict()``

Что добавлено в P1.1:
  * выбор backend'а: контейнер (OS-level изоляция) либо локальный процесс только
    для доверенного кода / явного opt-in — без автоматического fallback;
  * многофайловые проекты (``files``) и выбор точки входа (``entry``);
  * явный формат модулей JS/TS (ESM/CJS);
  * жёсткие лимиты: время, RSS-память, число процессов, CPU-время, объём вывода;
  * проверка целостности вердикта: доверенный хвост с тестами печатает одноразовый
    маркер, и без него успех не засчитывается.

Ограничения (важно): локальный процесс — не песочница; для Python в нём работает
best-effort guard (пути только внутри рабочего каталога, соединения только на
loopback). Полноценная изоляция ФС/сети даётся только контейнерным backend'ом.
"""

from __future__ import annotations

import os
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Dict, List, Optional, Sequence

import psutil

from baselogic.core import win_job
from baselogic.core.execution_backends import (
    BACKEND_CONTAINER,
    BACKEND_PROCESS,
    IsolationUnavailable,
    container_cli,
    container_image,
    probe_container,
    probe_process,
    select_backend,
)

DEFAULT_TIMEOUT_S = 20.0
DEFAULT_MEMORY_MB = 512
DEFAULT_MAX_OUTPUT_BYTES = 64 * 1024
#: Предел размера одного собираемого артефакта (results.jsonl и т.п.).
MAX_ARTIFACT_BYTES = 256 * 1024
DEFAULT_MAX_PROCESSES = 32
DEFAULT_CPUS = 1.0

STATUS_OK = "OK"
STATUS_COMPILE_ERROR = "COMPILE_ERROR"
STATUS_RUNTIME_ERROR = "RUNTIME_ERROR"
STATUS_TIMEOUT = "TIMEOUT"
STATUS_MEMORY_LIMIT = "MEMORY_LIMIT"
STATUS_OUTPUT_LIMIT = "OUTPUT_LIMIT"
STATUS_PROCESS_LIMIT = "PROCESS_LIMIT"
STATUS_CPU_LIMIT = "CPU_LIMIT"
STATUS_COMPILER_MISSING = "COMPILER_MISSING"
STATUS_SETUP_ERROR = "SETUP_ERROR"
STATUS_ISOLATION_UNAVAILABLE = "ISOLATION_UNAVAILABLE"
STATUS_TESTS_NOT_COMPLETED = "TESTS_NOT_COMPLETED"

# Статусы, означающие проблему окружения, а не ошибку модели.
ENVIRONMENT_STATUSES = frozenset(
    {STATUS_COMPILER_MISSING, STATUS_SETUP_ERROR, STATUS_ISOLATION_UNAVAILABLE}
)

SENTINEL_PREFIX = "__BC_TESTS_COMPLETED__"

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
    """Результат запуска: статус, вывод и измеренные ресурсы."""

    status: str
    exit_code: Optional[int] = None
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = 0
    peak_memory_mb: Optional[float] = None
    truncated: bool = False
    message: str = ""
    backend: str = ""
    isolation: str = ""
    unsafe: bool = False
    sentinel_ok: bool = False
    artifacts: Dict[str, str] = field(default_factory=dict)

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
            "backend": self.backend,
            "isolation": self.isolation,
            "unsafe": self.unsafe,
            "sentinel_ok": self.sentinel_ok,
            "artifacts": dict(self.artifacts),
        }


class _StreamPump(threading.Thread):
    """Читает поток, обрезая его по лимиту байт."""

    def __init__(self, stream, cap: int, on_overflow):
        super().__init__(daemon=True)
        self.stream = stream
        self.cap = cap
        self.buffer = bytearray()
        self.overflow = False
        self._on_overflow = on_overflow

    def run(self) -> None:
        try:
            while True:
                chunk = self.stream.read(8192)
                if not chunk:
                    break
                room = self.cap - len(self.buffer)
                if len(chunk) > room:
                    self.buffer += chunk[: max(room, 0)]
                    self.overflow = True
                    self._on_overflow()
                    break
                self.buffer += chunk
        except (OSError, ValueError):
            pass
        finally:
            try:
                self.stream.close()
            except OSError:
                pass

    def text(self) -> str:
        return bytes(self.buffer).decode("utf-8", errors="replace")


def _scrubbed_env(workdir: str) -> Dict[str, str]:
    """
    Минимальное окружение: без секретов и без путей проекта.

    Windows-специфичные системные переменные нужны рантаймам (node без
    SYSTEMROOT падает на инициализации CSPRNG). APPDATA/LOCALAPPDATA
    намеренно не прокидываются.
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


def _tree(pid: int) -> List[psutil.Process]:
    try:
        root = psutil.Process(pid)
        return [root, *root.children(recursive=True)]
    except psutil.Error:
        return []


def _tree_memory_mb(pid: int) -> float:
    total = 0
    for proc in _tree(pid):
        try:
            total += proc.memory_info().rss
        except psutil.Error:
            continue
    return total / (1024 * 1024)


def _tree_process_count(pid: int) -> int:
    return len(_tree(pid))


def _tree_cpu_seconds(pid: int) -> float:
    total = 0.0
    for proc in _tree(pid):
        try:
            times = proc.cpu_times()
            total += float(times.user) + float(times.system)
        except psutil.Error:
            continue
    return total


def _kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    procs = _tree(proc.pid)
    for child in reversed(procs):
        try:
            child.kill()
        except psutil.Error:
            continue
    try:
        proc.kill()
    except OSError:
        pass


def _run_process(
    cmd: List[str],
    workdir: str,
    *,
    timeout_s: float,
    memory_mb: int,
    max_output_bytes: int,
    backend: str,
    max_processes: int = DEFAULT_MAX_PROCESSES,
    cpu_limit_s: Optional[float] = None,
) -> RunOutcome:
    """Запускает команду с лимитами по времени, памяти, процессам и выводу."""
    kwargs: Dict[str, object] = {
        "cwd": workdir,
        "env": _scrubbed_env(workdir),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
    }
    if os.name == "nt":
        kwargs["creationflags"] = (
            subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        )
    else:
        kwargs["start_new_session"] = True

    started = time.monotonic()
    job = None
    try:
        if win_job.IS_SUPPORTED:
            # Процесс создаётся приостановленным и попадает в job до первого
            # исполнения: окна, в котором потомство осталось бы без лимитов, нет.
            proc, job = win_job.popen_in_job(
                cmd,
                # ACTIVE_PROCESS — жёсткий backstop вдвое выше диагностического
                # порога: статус PROCESS_LIMIT выдаёт наблюдатель, а job
                # гарантирует, что дерево не разрастётся даже при гонке.
                win_job.JobLimits(memory_mb=memory_mb, max_processes=max(max_processes * 4, 8)),
                **kwargs,
            )
        else:
            proc = subprocess.Popen(cmd, **kwargs)  # noqa: S603 — команда формируется нами
    except win_job.JobError as exc:
        return RunOutcome(
            status=STATUS_SETUP_ERROR,
            message=f"не удалось применить лимиты процесса: {exc}",
            backend=backend,
        )
    except OSError as exc:
        return RunOutcome(
            status=STATUS_COMPILER_MISSING,
            message=f"не удалось запустить {cmd[0]!r}: {exc}",
            backend=backend,
        )

    limit: Dict[str, Optional[str]] = {"status": None}

    def apply_limit(status: str) -> None:
        if limit["status"] is None:
            limit["status"] = status
        if job is not None:
            # Атомарно убивает всё дерево, включая процессы, которых мы ещё не
            # успели увидеть (psutil работает по снимку).
            job.terminate()
        else:
            _kill_tree(proc)

    out_pump = _StreamPump(proc.stdout, max_output_bytes, lambda: apply_limit(STATUS_OUTPUT_LIMIT))
    err_pump = _StreamPump(proc.stderr, max_output_bytes, lambda: apply_limit(STATUS_OUTPUT_LIMIT))
    out_pump.start()
    err_pump.start()

    deadline = started + timeout_s
    peak_mb = 0.0
    while True:
        code = proc.poll()
        if code is not None:
            break
        peak_mb = max(peak_mb, _tree_memory_mb(proc.pid))
        if peak_mb > memory_mb:
            apply_limit(STATUS_MEMORY_LIMIT)
            break
        if _tree_process_count(proc.pid) > max_processes:
            apply_limit(STATUS_PROCESS_LIMIT)
            break
        if cpu_limit_s is not None and _tree_cpu_seconds(proc.pid) > cpu_limit_s:
            apply_limit(STATUS_CPU_LIMIT)
            break
        if time.monotonic() > deadline:
            apply_limit(STATUS_TIMEOUT)
            break
        if limit["status"] is not None:
            break
        time.sleep(0.02)

    try:
        code = proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        apply_limit(STATUS_TIMEOUT)
        code = proc.poll()
    out_pump.join(timeout=5)
    err_pump.join(timeout=5)

    job_peak = job.peak_memory_mb() if job is not None else None
    if job is not None:
        job.close()  # KILL_ON_JOB_CLOSE: подстраховка от осиротевших процессов
    peak_mb = max(peak_mb, job_peak or 0.0, _tree_memory_mb(proc.pid))
    duration_ms = int((time.monotonic() - started) * 1000)
    status = limit["status"]
    if status is None:
        status = STATUS_OK if code == 0 else STATUS_RUNTIME_ERROR
        # Job Object отказывает в выделении памяти вместо убийства процесса,
        # поэтому нехватку памяти видно как MemoryError внутри кода модели.
        if status == STATUS_RUNTIME_ERROR and "MemoryError" in err_pump.text():
            status = STATUS_MEMORY_LIMIT

    return RunOutcome(
        status=status,
        exit_code=code,
        stdout=out_pump.text(),
        stderr=err_pump.text(),
        duration_ms=duration_ms,
        peak_memory_mb=round(peak_mb, 1) if peak_mb else None,
        truncated=out_pump.overflow or err_pump.overflow,
        backend=backend,
    )


def _run_container(
    language: str,
    workdir: str,
    script: str,
    *,
    timeout_s: float,
    memory_mb: int,
    max_output_bytes: int,
    cpus: float,
    max_processes: int,
) -> RunOutcome:
    """Выполняет команду внутри контейнера: отдельная ФС, без сети, лимиты ядром."""
    cli = container_cli()
    probe = probe_container(language)
    if not cli or not probe.available:
        return RunOutcome(
            status=STATUS_ISOLATION_UNAVAILABLE,
            message=probe.reason or "контейнерный backend недоступен",
            backend=BACKEND_CONTAINER,
        )

    image = container_image(language)
    cmd = [
        cli,
        "run",
        "--rm",
        "--network=none",
        f"--memory={int(memory_mb)}m",
        f"--memory-swap={int(memory_mb)}m",
        f"--cpus={cpus}",
        f"--pids-limit={int(max_processes)}",
        "--read-only",
        "--tmpfs",
        "/tmp:rw,size=64m",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "-v",
        f"{os.path.abspath(workdir)}:/work",
        "-w",
        "/work",
        image,
        "sh",
        "-lc",
        script,
    ]
    outcome = _run_process(
        cmd,
        workdir,
        timeout_s=timeout_s,
        memory_mb=memory_mb * 2,  # контроль памяти делает docker, здесь только страховка
        max_output_bytes=max_output_bytes,
        backend=BACKEND_CONTAINER,
        max_processes=max_processes + 8,
    )
    return outcome


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _collect(workdir: str, names: Sequence[str]) -> Dict[str, str]:
    """
    Читает перечисленные файлы из рабочего каталога до его удаления.

    Размер каждого артефакта ограничен: код модели может писать произвольно
    много, а артефакты уходят в отчёт и в память процесса.
    """
    collected: Dict[str, str] = {}
    for name in names:
        path = Path(workdir) / name
        try:
            if not path.is_file():
                continue
            with path.open("rb") as handle:
                data = handle.read(MAX_ARTIFACT_BYTES + 1)
            truncated = len(data) > MAX_ARTIFACT_BYTES
            text = data[:MAX_ARTIFACT_BYTES].decode("utf-8", errors="replace")
            collected[name] = text + ("<truncated>" if truncated else "")
        except OSError:
            continue
    return collected


def _tail(outcome: RunOutcome, limit: int = 400) -> str:
    text = (outcome.stderr or outcome.stdout or outcome.message).strip()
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
        backend=outcome.backend,
    )


def _safe_relpath(name: str) -> str:
    """Отклоняет абсолютные пути и выход за пределы рабочего каталога."""
    normalized = Path(name)
    if normalized.is_absolute() or ".." in normalized.parts or not normalized.parts:
        raise ValueError(f"недопустимый путь файла проекта: {name!r}")
    return normalized.as_posix()


def _write_project(workdir: str, files: Dict[str, str]) -> None:
    root = Path(workdir)
    for name, content in files.items():
        _write(root / _safe_relpath(name), content)


def _sentinel_tail(language: str, test_code: str, token: str) -> str:
    marker = f"{SENTINEL_PREFIX} {token}"
    if language == "python":
        return f"\n# === TRUSTED TESTS ===\n{test_code}\nprint({marker!r})\n"
    if language in ("javascript", "typescript"):
        return f"\n// === TRUSTED TESTS ===\n{test_code}\nconsole.log({marker!r});\n"
    return ""


def _check_sentinel(outcome: RunOutcome, token: str) -> RunOutcome:
    marker = f"{SENTINEL_PREFIX} {token}"
    if marker in outcome.stdout:
        return RunOutcome(
            status=outcome.status,
            exit_code=outcome.exit_code,
            stdout=outcome.stdout.replace(marker, "").strip(),
            stderr=outcome.stderr,
            duration_ms=outcome.duration_ms,
            peak_memory_mb=outcome.peak_memory_mb,
            truncated=outcome.truncated,
            message=outcome.message,
            backend=outcome.backend,
            sentinel_ok=True,
        )
    if outcome.status == STATUS_OK:
        return RunOutcome(
            status=STATUS_TESTS_NOT_COMPLETED,
            exit_code=outcome.exit_code,
            stdout=outcome.stdout,
            stderr=outcome.stderr,
            duration_ms=outcome.duration_ms,
            peak_memory_mb=outcome.peak_memory_mb,
            truncated=outcome.truncated,
            message="доверенные тесты не были выполнены до конца (нет маркера завершения)",
            backend=outcome.backend,
            sentinel_ok=False,
        )
    return RunOutcome(
        status=outcome.status,
        exit_code=outcome.exit_code,
        stdout=outcome.stdout,
        stderr=outcome.stderr,
        duration_ms=outcome.duration_ms,
        peak_memory_mb=outcome.peak_memory_mb,
        truncated=outcome.truncated,
        message=outcome.message,
        backend=outcome.backend,
        sentinel_ok=False,
    )


def _python_entry_files(code: str, test_code: str, preamble: str, token: str, entry: str) -> Dict[str, str]:
    source = _PYTHON_GUARD + "\n" + preamble + "\n" + code + "\n"
    if test_code.strip():
        source += _sentinel_tail("python", test_code, token)
    return {entry: source}


def _node_entry_files(code: str, test_code: str, preamble: str, token: str, entry: str) -> Dict[str, str]:
    source = f"{preamble}\n{code}\n"
    if test_code.strip():
        source += _sentinel_tail("javascript", test_code, token)
    return {entry: source}


def _typescript_entry_files(code: str, test_code: str, preamble: str, token: str, entry: str) -> Dict[str, str]:
    source = f"{preamble}\n{code}\n"
    if test_code.strip():
        source += _sentinel_tail("typescript", test_code, token)
    return {entry: source}


def _kotlin_entry_files(code: str, test_code: str, entry: str, extra: Dict[str, str]) -> Dict[str, str]:
    files = dict(extra)
    files[entry] = code
    if test_code.strip():
        # Доверенные проверки Kotlin живут в отдельном файле со своим main().
        files["TrustedTests.kt"] = f"fun main() {{\n{test_code}\n}}\n"
    return files


def run_project(
    language: str,
    files: Dict[str, str],
    *,
    entry: Optional[str] = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    memory_mb: int = DEFAULT_MEMORY_MB,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    max_processes: int = DEFAULT_MAX_PROCESSES,
    cpus: float = DEFAULT_CPUS,
    cpu_limit_s: Optional[float] = None,
    module_format: Optional[str] = None,
    backend: Optional[str] = None,
    trusted: bool = False,
    allow_process_fallback: bool = False,
    collect: Sequence[str] = (),
) -> RunOutcome:
    """Запускает многофайловый проект (файлы уже подготовлены вызывающей стороной)."""
    return _execute(
        language,
        files={},
        code="",
        test_code="",
        preamble="",
        entry=entry,
        preset_files=files,
        timeout_s=timeout_s,
        memory_mb=memory_mb,
        max_output_bytes=max_output_bytes,
        max_processes=max_processes,
        cpus=cpus,
        cpu_limit_s=cpu_limit_s,
        module_format=module_format,
        backend=backend,
        trusted=trusted,
        allow_process_fallback=allow_process_fallback,
        collect=collect,
    )


def run_code(
    language: str,
    code: str,
    *,
    test_code: str = "",
    preamble: str = "",
    files: Optional[Dict[str, str]] = None,
    entry: Optional[str] = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    memory_mb: int = DEFAULT_MEMORY_MB,
    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES,
    max_processes: int = DEFAULT_MAX_PROCESSES,
    cpus: float = DEFAULT_CPUS,
    cpu_limit_s: Optional[float] = None,
    module_format: Optional[str] = None,
    backend: Optional[str] = None,
    trusted: bool = False,
    allow_process_fallback: bool = False,
    collect: Sequence[str] = (),
) -> RunOutcome:
    """
    Запускает код модели и возвращает ``RunOutcome``.

    ``backend=None`` означает «безопасный путь»: контейнер, а если его нет —
    ``ISOLATION_UNAVAILABLE`` (для недоверенного кода) либо локальный процесс,
    если код помечен доверенным / дан явный opt-in.
    """
    return _execute(
        language,
        files=files or {},
        code=code,
        test_code=test_code,
        preamble=preamble,
        entry=entry,
        preset_files=None,
        timeout_s=timeout_s,
        memory_mb=memory_mb,
        max_output_bytes=max_output_bytes,
        max_processes=max_processes,
        cpus=cpus,
        cpu_limit_s=cpu_limit_s,
        module_format=module_format,
        backend=backend,
        trusted=trusted,
        allow_process_fallback=allow_process_fallback,
        collect=collect,
    )


def _execute(
    language: str,
    *,
    files: Dict[str, str],
    code: str,
    test_code: str,
    preamble: str,
    entry: Optional[str],
    preset_files: Optional[Dict[str, str]],
    timeout_s: float,
    memory_mb: int,
    max_output_bytes: int,
    max_processes: int,
    cpus: float,
    cpu_limit_s: Optional[float],
    module_format: Optional[str],
    backend: Optional[str],
    trusted: bool,
    allow_process_fallback: bool,
    collect: Sequence[str] = (),
) -> RunOutcome:
    language = (language or "").lower()
    if language not in ("python", "javascript", "typescript", "kotlin"):
        return RunOutcome(
            status=STATUS_SETUP_ERROR,
            message=f"язык не поддерживается исполнителем: {language!r}",
        )

    try:
        selected = _resolve_backend(
            language, backend=backend, trusted=trusted, allow=allow_process_fallback
        )
    except IsolationUnavailable as exc:
        return RunOutcome(
            status=STATUS_ISOLATION_UNAVAILABLE,
            message=f"безопасный backend недоступен: {exc}",
        )

    isolation = selected.isolation
    # Небезопасным считается запуск недоверенного кода в локальном процессе,
    # то есть через явный opt-in: такие записи не должны попадать в рейтинг.
    unsafe = selected.name == BACKEND_PROCESS and not trusted

    def final(outcome: RunOutcome) -> RunOutcome:
        return replace(outcome, isolation=isolation, unsafe=unsafe)

    token = secrets.token_hex(16)
    workdir = tempfile.mkdtemp(prefix="bc-iot-")
    try:
        prepared = _prepare(
            language,
            code=code,
            test_code=test_code,
            preamble=preamble,
            entry=entry,
            files=files,
            preset_files=preset_files,
            token=token,
            module_format=module_format,
            memory_mb=memory_mb,
        )
        if isinstance(prepared, RunOutcome):
            return final(prepared)
        project, run_cmd, compile_cmd = prepared
        try:
            _write_project(workdir, project)
        except (ValueError, OSError) as exc:
            return final(
                RunOutcome(status=STATUS_SETUP_ERROR, message=f"подготовка проекта: {exc}")
            )

        in_container = selected.name == BACKEND_CONTAINER

        if compile_cmd:
            compiled = _launch(
                language,
                compile_cmd,
                workdir,
                in_container=in_container,
                timeout_s=max(timeout_s, 180.0),
                # Компиляторам (kotlinc/tsc) нужен запас памяти сверх лимита рантайма.
                memory_mb=max(memory_mb, 4096),
                max_output_bytes=max_output_bytes,
                max_processes=max_processes,
                cpus=cpus,
                cpu_limit_s=None,
            )
            if compiled.is_environment_problem():
                return final(compiled)
            if not compiled.is_ok():
                # Не перекрываем диагноз лимитов: иначе нехватка памяти при
                # компиляции выглядела бы как ошибка кода модели.
                if compiled.status in (
                    STATUS_MEMORY_LIMIT,
                    STATUS_TIMEOUT,
                    STATUS_OUTPUT_LIMIT,
                    STATUS_PROCESS_LIMIT,
                    STATUS_CPU_LIMIT,
                ):
                    return final(compiled)
                return final(
                    _with_status(
                        compiled,
                        STATUS_COMPILE_ERROR,
                        f"compile: {_tail(compiled) or compiled.status}",
                    )
                )

        outcome = _launch(
            language,
            run_cmd,
            workdir,
            in_container=in_container,
            timeout_s=timeout_s,
            memory_mb=memory_mb,
            max_output_bytes=max_output_bytes,
            max_processes=max_processes,
            cpus=cpus,
            cpu_limit_s=cpu_limit_s,
        )
        if test_code.strip() and language in ("python", "javascript", "typescript"):
            outcome = _check_sentinel(outcome, token)
        if collect:
            outcome = replace(outcome, artifacts=_collect(workdir, collect))
        return final(outcome)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _launch(
    language: str,
    cmd: List[str],
    workdir: str,
    *,
    in_container: bool,
    timeout_s: float,
    memory_mb: int,
    max_output_bytes: int,
    max_processes: int,
    cpus: float,
    cpu_limit_s: Optional[float],
) -> RunOutcome:
    """Запускает подготовленную команду выбранным backend'ом."""
    if in_container:
        return _run_container(
            language,
            workdir,
            shlex.join(cmd),
            timeout_s=timeout_s,
            memory_mb=memory_mb,
            max_output_bytes=max_output_bytes,
            cpus=cpus,
            max_processes=max_processes,
        )
    return _run_process(
        cmd,
        workdir,
        timeout_s=timeout_s,
        memory_mb=memory_mb,
        max_output_bytes=max_output_bytes,
        backend=BACKEND_PROCESS,
        max_processes=max_processes,
        cpu_limit_s=cpu_limit_s,
    )


def _resolve_backend(
    language: str, *, backend: Optional[str], trusted: bool, allow: bool
):
    if backend == BACKEND_PROCESS:
        if not (trusted or allow):
            raise IsolationUnavailable(
                "локальный процесс запрещён для недоверенного кода (нет явного opt-in)"
            )
        return probe_process()
    if backend == BACKEND_CONTAINER:
        probe = probe_container(language)
        if not probe.available:
            raise IsolationUnavailable(probe.reason or "контейнер недоступен")
        return probe
    return select_backend(language, require_isolation=not trusted, allow_process=allow)


def _prepare(
    language: str,
    *,
    code: str,
    test_code: str,
    preamble: str,
    entry: Optional[str],
    files: Dict[str, str],
    preset_files: Optional[Dict[str, str]],
    token: str,
    module_format: Optional[str],
    memory_mb: int = DEFAULT_MEMORY_MB,
):
    """
    Готовит файлы проекта и команды (компиляция + запуск) списком аргументов.

    Список, а не строка: пути с пробелами (например, kotlinc из Android Studio)
    не ломают вызов, и локальный backend работает без shell.
    """
    project: Dict[str, str]
    if preset_files is not None:
        project = dict(preset_files)
    elif language == "python":
        entry = entry or "main.py"
        project = {**_python_entry_files(code, test_code, preamble, token, entry), **files}
    elif language == "javascript":
        fmt = (module_format or "esm").lower()
        if fmt not in ("esm", "cjs"):
            return RunOutcome(
                status=STATUS_SETUP_ERROR,
                message=f"неизвестный формат модуля JS: {module_format!r}",
            )
        entry = entry or ("main.mjs" if fmt == "esm" else "main.cjs")
        project = {**_node_entry_files(code, test_code, preamble, token, entry), **files}
    elif language == "typescript":
        fmt = (module_format or "cjs").lower()
        if fmt not in ("esm", "cjs"):
            return RunOutcome(
                status=STATUS_SETUP_ERROR,
                message=f"неизвестный формат модуля TS: {module_format!r}",
            )
        entry = entry or "main.ts"
        project = {**_typescript_entry_files(code, test_code, preamble, token, entry), **files}
    else:
        entry = entry or "Main.kt"
        project = _kotlin_entry_files(code, test_code, entry, files)

    entry = entry or _default_entry(language, project, module_format)

    if language == "python":
        compile_cmd = [
            sys.executable,
            "-I",
            "-B",
            "-c",
            f"import py_compile; py_compile.compile({entry!r}, doraise=True)",
        ]
        # -I (изолированный режим) подразумевает -P и не добавляет каталог скрипта
        # в sys.path, поэтому многофайловые проекты запускаются через runpy с явным
        # добавлением рабочего каталога.
        bootstrap = (
            "import runpy, sys; sys.path.insert(0, '.'); "
            f"runpy.run_path({entry!r}, run_name='__main__')"
        )
        return project, [sys.executable, "-I", "-B", "-c", bootstrap], compile_cmd

    if language == "javascript":
        node = _which("node")
        if node is None:
            return RunOutcome(status=STATUS_COMPILER_MISSING, message="не найден: node")
        return project, [node, entry], None

    if language == "typescript":
        tsc = _which("tsc")
        node = _which("node")
        if tsc is None or node is None:
            missing = ", ".join(
                name for name, value in (("tsc", tsc), ("node", node)) if value is None
            )
            return RunOutcome(status=STATUS_COMPILER_MISSING, message=f"не найдены: {missing}")
        fmt = (module_format or "cjs").lower()
        module_flag = "esnext" if fmt == "esm" else "commonjs"
        if fmt == "esm":
            # tsc всегда пишет .js; ESM-семантику для Node задаёт package.json.
            project.setdefault("package.json", '{"type": "module"}\n')
        compile_cmd = [
            tsc,
            "--target",
            "es2020",
            "--module",
            module_flag,
            "--moduleResolution",
            "bundler" if fmt == "esm" else "node",
            "--outDir",
            "out",
            entry,
        ]
        out_name = Path(entry).with_suffix(".js").as_posix()
        return project, [node, f"out/{out_name}"], compile_cmd

    kotlinc = _kotlin_compiler()
    java = _which("java")
    if kotlinc is None or java is None:
        missing = ", ".join(
            name for name, value in (("kotlinc", kotlinc), ("java", java)) if not value
        )
        return RunOutcome(status=STATUS_COMPILER_MISSING, message=f"не найдены: {missing}")
    sources = [name for name in project if name.endswith(".kt")]
    # JVM по умолчанию резервирует под heap четверть ОЗУ — больше лимита job,
    # поэтому heap задаётся явно от лимита памяти.
    heap_mb = max(64, int(memory_mb * 0.6))
    compile_cmd = [
        *kotlinc,
        f"-J-Xmx{min(heap_mb * 3, 1536)}m",
        "-d",
        "app.jar",
        *sources,
    ]
    stdlib = _kotlin_stdlib()
    classpath = "app.jar" + (os.pathsep + stdlib if stdlib else "")
    run_cmd = [
        java,
        f"-Xmx{heap_mb}m",
        "-cp",
        classpath,
        _kotlin_main_class(project, entry, test_code),
    ]
    return project, run_cmd, compile_cmd


def _default_entry(language: str, project: Dict[str, str], module_format: Optional[str]) -> str:
    if language == "python":
        return "main.py" if "main.py" in project else sorted(project)[0]
    if language == "javascript":
        for candidate in ("main.mjs", "main.js", "index.mjs", "index.js"):
            if candidate in project:
                return candidate
        return sorted(project)[0]
    if language == "typescript":
        for candidate in ("main.ts", "index.ts"):
            if candidate in project:
                return candidate
        return sorted(project)[0]
    for candidate in ("Main.kt", "main.kt"):
        if candidate in project:
            return candidate
    return sorted(project)[0]


def _kotlin_main_class(project: Dict[str, str], entry: str, test_code: str) -> str:
    if test_code.strip() and "TrustedTests.kt" in project:
        return "TrustedTestsKt"
    return Path(entry).stem + "Kt"


def _kotlin_compiler() -> Optional[List[str]]:
    """kotlinc из PATH либо полная сборка компилятора из Android Studio."""
    binary = _which("kotlinc")
    if binary:
        return [binary]
    for candidate in _kotlinc_candidates():
        if candidate:
            return [candidate]
    return None


def _kotlinc_candidates() -> List[str]:
    """Полные сборки kotlinc (Android Studio, BC_KOTLINC, /opt)."""
    candidates: List[str] = []
    env_path = os.environ.get("BC_KOTLINC")
    if env_path:
        candidates.append(env_path)
    for root in (
        r"C:\Program Files\Android\Android Studio\plugins\Kotlin\kotlinc\bin\kotlinc.bat",
        r"C:\Program Files\Android\Android Studio\plugins\Kotlin\kotlinc\bin\kotlinc",
        "/opt/kotlinc/bin/kotlinc",
    ):
        if os.path.exists(root):
            candidates.append(root)
    return candidates


def _kotlin_stdlib() -> str:
    """Путь к kotlin-stdlib.jar рядом с найденным kotlinc (или пустая строка)."""
    for compiler in _kotlinc_candidates():
        lib_dir = Path(compiler).parent.parent / "lib"
        if not lib_dir.is_dir():
            continue
        stdlib = lib_dir / "kotlin-stdlib.jar"
        if stdlib.exists():
            return str(stdlib)
    return ""


def _which(name: str) -> Optional[str]:
    return shutil.which(name)
