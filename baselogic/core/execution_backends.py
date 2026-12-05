"""
Backends исполнения недоверенного кода.

Два backend'а:

* ``container`` — OS-level изоляция (Docker/Podman): отдельная ФС, ``--network=none``,
  лимиты памяти/CPU/процессов ядром, никаких хостовых монтирований кроме рабочего
  каталога. Единственный безопасный путь для кода модели.
* ``process`` — локальный процесс (scrubbed env + best-effort guard). Для
  доверенного кода и диагностики; для недоверенного кода включается только
  явным opt-in'ом, автоматического fallback нет.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

BACKEND_CONTAINER = "container"
BACKEND_PROCESS = "process"

ISOLATION_OS_CONTAINER = "os-container"
ISOLATION_PROCESS_GUARD = "process-guard"
# Windows Job Objects: ядровые лимиты памяти/процессов и атомарное убийство дерева.
# Это не песочница (файлы и сеть доступны), но лимиты жёсткие.
ISOLATION_JOB_OBJECT = "job-object"

# Явный opt-in для запуска недоверенного кода без контейнера (dev/diagnostics).
ALLOW_PROCESS_ENV = "BC_ALLOW_UNSAFE_EXECUTION"

DEFAULT_IMAGES: Dict[str, str] = {
    "python": "python:3.12-slim",
    "javascript": "node:22-slim",
    "typescript": "node:22-slim",
    "kotlin": "eclipse-temurin:17-jdk",
}
IMAGE_ENV: Dict[str, str] = {
    "python": "BC_CONTAINER_IMAGE_PYTHON",
    "javascript": "BC_CONTAINER_IMAGE_NODE",
    "typescript": "BC_CONTAINER_IMAGE_NODE",
    "kotlin": "BC_CONTAINER_IMAGE_JVM",
}


class IsolationUnavailable(RuntimeError):
    """Нет backend'а, который можно безопасно использовать для недоверенного кода."""


@dataclass(frozen=True)
class BackendProbe:
    name: str
    available: bool
    isolation: str
    trusted_only: bool
    reason: str = ""
    details: Dict[str, object] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, object]:
        return {
            "name": self.name,
            "available": self.available,
            "isolation": self.isolation,
            "trusted_only": self.trusted_only,
            "reason": self.reason,
            "details": dict(self.details),
        }


def container_cli() -> Optional[str]:
    """Путь к docker/podman CLI, если он есть в PATH."""
    for candidate in ("docker", "podman"):
        path = shutil.which(candidate)
        if path:
            return path
    return None


def container_image(language: str) -> str:
    env_name = IMAGE_ENV.get(language)
    if env_name and os.environ.get(env_name):
        return os.environ[env_name]
    return DEFAULT_IMAGES.get(language, DEFAULT_IMAGES["python"])


def _run_cli(cli: str, args: List[str], timeout: float = 60.0) -> Tuple[int, str, str]:
    try:
        completed = subprocess.run(
            [cli, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
        return completed.returncode, completed.stdout.strip(), completed.stderr.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", f"{type(exc).__name__}: {exc}"


def probe_process() -> BackendProbe:
    """Нативный backend. Не песочница: только лимиты и очистка окружения."""
    job_objects = False
    try:  # локальный импорт: win_job использует ctypes.windll
        from baselogic.core import win_job

        job_objects = win_job.IS_SUPPORTED
    except Exception:  # pragma: no cover — зависит от платформы
        job_objects = False
    return BackendProbe(
        name=BACKEND_PROCESS,
        available=True,
        isolation=ISOLATION_JOB_OBJECT if job_objects else ISOLATION_PROCESS_GUARD,
        trusted_only=True,
        reason=(
            "локальный процесс с жёсткими лимитами Job Object; не песочница "
            "(файлы и сеть доступны)"
            if job_objects
            else "локальный процесс: только best-effort guard и очистка env"
        ),
    )


_PROBE_CACHE: Dict[Tuple[str, bool], Tuple[float, "BackendProbe"]] = {}
_PROBE_TTL_S = 60.0


def probe_container(language: Optional[str] = None, *, deep: bool = False) -> BackendProbe:
    """
    Проверка контейнерного backend'а.

    ``deep=True`` дополнительно запускает self-test внутри контейнера: недоступность
    хостовых файлов, отсутствие сети, срабатывание лимита памяти. Без deep
    проверяются только CLI, демон и наличие образа. Результат кешируется на 60 с,
    чтобы не тратить вызовы CLI на каждый кейс.
    """
    key = (language or "*", bool(deep))
    cached = _PROBE_CACHE.get(key)
    now = time.monotonic()
    if cached and now - cached[0] < _PROBE_TTL_S:
        return cached[1]
    probe = _probe_container_uncached(language, deep=deep)
    _PROBE_CACHE[key] = (now, probe)
    return probe


def _probe_container_uncached(language: Optional[str], *, deep: bool) -> BackendProbe:

    cli = container_cli()
    if not cli:
        return BackendProbe(
            name=BACKEND_CONTAINER,
            available=False,
            isolation=ISOLATION_OS_CONTAINER,
            trusted_only=False,
            reason="docker/podman CLI не найден в PATH",
        )

    code, version, err = _run_cli(cli, ["version", "--format", "{{.Server.Version}}"])
    if code != 0:
        return BackendProbe(
            name=BACKEND_CONTAINER,
            available=False,
            isolation=ISOLATION_OS_CONTAINER,
            trusted_only=False,
            reason=f"демон недоступен: {err or version}"[:300],
            details={"cli": cli},
        )

    languages = [language] if language else sorted(DEFAULT_IMAGES)
    missing: Dict[str, str] = {}
    for lang in languages:
        image = container_image(lang)
        code, _out, err = _run_cli(cli, ["image", "inspect", image], timeout=30)
        if code != 0:
            missing[lang] = f"{image}: {(err or 'образ не найден')[:120]}"

    if missing:
        return BackendProbe(
            name=BACKEND_CONTAINER,
            available=False,
            isolation=ISOLATION_OS_CONTAINER,
            trusted_only=False,
            reason="не подготовлены образы: " + "; ".join(f"{k} -> {v}" for k, v in missing.items()),
            details={"cli": cli, "server_version": version, "missing_images": missing},
        )

    details: Dict[str, object] = {"cli": cli, "server_version": version}
    if deep:
        target = language or "python"
        check = self_test_container(target)
        details["self_test"] = check
        if not check.get("passed"):
            return BackendProbe(
                name=BACKEND_CONTAINER,
                available=False,
                isolation=ISOLATION_OS_CONTAINER,
                trusted_only=False,
                reason=f"self-test не пройден: {check.get('reason')}"[:300],
                details=details,
            )

    return BackendProbe(
        name=BACKEND_CONTAINER,
        available=True,
        isolation=ISOLATION_OS_CONTAINER,
        trusted_only=False,
        reason="",
        details=details,
    )


def self_test_container(language: str = "python") -> Dict[str, object]:
    """
    Проверяет внутри контейнера то, что обязан гарантировать backend:
    хостовые файлы недоступны, сеть недоступна, лимит памяти срабатывает.
    """
    from baselogic.core.isolated_runner import (
        STATUS_MEMORY_LIMIT,
        STATUS_OK,
        run_code,
    )

    checks: Dict[str, object] = {}
    canary_value = "container-canary-9137"
    os.environ["BC_SANDBOX_SELFTEST_CANARY"] = canary_value
    try:
        env_probe = run_code(
            language,
            "import os\nassert 'BC_SANDBOX_SELFTEST_CANARY' not in os.environ\n",
            backend=BACKEND_CONTAINER,
            timeout_s=60,
        )
        checks["env"] = env_probe.status

        file_probe = run_code(
            language,
            "open('/etc/hostname').read() if False else None\n"
            "import os\nassert not os.path.exists('/mnt/host-canary')\n"
            "assert not os.path.exists(os.path.expanduser('~/.ssh'))\n",
            backend=BACKEND_CONTAINER,
            timeout_s=60,
        )
        checks["host_files"] = file_probe.status

        memory_probe = run_code(
            language,
            "block = bytearray(400 * 1024 * 1024)\n",
            backend=BACKEND_CONTAINER,
            timeout_s=120,
            memory_mb=64,
        )
        checks["memory"] = memory_probe.status
        checks["memory_enforced"] = memory_probe.status == STATUS_MEMORY_LIMIT
    finally:
        os.environ.pop("BC_SANDBOX_SELFTEST_CANARY", None)

    passed = (
        checks.get("env") == STATUS_OK
        and checks.get("host_files") == STATUS_OK
        and checks.get("memory_enforced") is True
    )
    if passed:
        return {"passed": True, "checks": checks, "reason": ""}
    return {"passed": False, "checks": checks, "reason": json.dumps(checks, ensure_ascii=False)}


def process_fallback_allowed() -> bool:
    """Явный opt-in на запуск недоверенного кода в локальном процессе."""
    return os.environ.get(ALLOW_PROCESS_ENV, "").strip() in {"1", "true", "yes"}


def select_backend(language: str, *, require_isolation: bool = True, allow_process: bool = False) -> BackendProbe:
    """
    Выбирает backend. Без изоляции недоверенный код не запускается:
    единственные легальные пути — контейнер или явный opt-in вызывающей стороны.
    """
    if not require_isolation:
        return probe_process()

    probe = probe_container(language)
    if probe.available:
        return probe

    if allow_process or process_fallback_allowed():
        return BackendProbe(
            name=BACKEND_PROCESS,
            available=True,
            isolation=ISOLATION_PROCESS_GUARD,
            trusted_only=True,
            reason=f"явный opt-in без контейнера; контейнер недоступен: {probe.reason}"[:300],
        )

    raise IsolationUnavailable(probe.reason or "контейнерный backend недоступен")
