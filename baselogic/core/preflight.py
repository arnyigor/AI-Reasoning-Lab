"""
Preflight-проверка окружений исполнения сгенерированного кода.

Смысл: отсутствие компилятора или рантайма — это ошибка инфраструктуры, а не
ошибка модели. Такие задачи не должны ни запускаться, ни засчитываться как
провал. Проверка вызывается до старта бенчмарка и логируется в отчёт прогона.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import Dict, Optional

log = logging.getLogger(__name__)

# Язык задачи -> (человеческое имя инструмента, искомый исполняемый файл)
LANGUAGE_TOOLS: Dict[str, tuple[str, str]] = {
    "python": ("Python", sys.executable),
    "javascript": ("Node.js", "node"),
    "typescript": ("TypeScript (tsc)", "tsc"),
    "java": ("Java", "java"),
    "kotlin": ("Kotlin (kotlinc)", "kotlinc"),
}

_VERSION_ARGS: Dict[str, list[str]] = {
    "python": ["--version"],
    "javascript": ["--version"],
    "typescript": ["--version"],
    "java": ["-version"],
    "kotlin": ["-version"],
}

# Язык -> все бинарники, без которых исполнение невозможно.
_REQUIRED_BINARIES: Dict[str, tuple[str, ...]] = {
    "python": (sys.executable,),
    "javascript": ("node",),
    "typescript": ("tsc", "node"),
    "java": ("java",),
    "kotlin": ("kotlinc", "java"),
}


def _required_binaries(language: str) -> tuple[str, ...]:
    entry = LANGUAGE_TOOLS.get(language)
    if entry is None:
        return ()
    return _REQUIRED_BINARIES.get(language, (entry[1],))


@dataclass(frozen=True)
class EnvironmentStatus:
    """Состояние одного окружения исполнения."""

    language: str
    name: str
    ready: bool
    executable: Optional[str] = None
    version: Optional[str] = None
    detail: str = ""

    def to_dict(self) -> Dict[str, object]:
        return {
            "language": self.language,
            "name": self.name,
            "ready": self.ready,
            "executable": self.executable,
            "version": self.version,
            "detail": self.detail,
        }


def _read_version(binary: str, args: list[str]) -> Optional[str]:
    try:
        completed = subprocess.run(
            [binary] + args,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    output = (completed.stdout or completed.stderr or "").strip()
    if not output:
        return None
    return output.splitlines()[0][:80]


def tool_status() -> Dict[str, bool]:
    """Доступность инструментов по языкам задач."""
    return {language: language_ready(language) for language in LANGUAGE_TOOLS}


def language_ready(language: str) -> bool:
    """Готов ли рантайм/компилятор для языка задачи (все нужные бинарники)."""
    binaries = _required_binaries(language)
    if not binaries:
        return False
    return all(shutil.which(binary) is not None for binary in binaries)


def check_environment(language: str, *, with_version: bool = True) -> EnvironmentStatus:
    """Подробное состояние окружения для конкретного языка."""
    entry = LANGUAGE_TOOLS.get(language)
    if entry is None:
        return EnvironmentStatus(
            language=language,
            name=language,
            ready=False,
            detail="язык не поддерживается",
        )
    name, _primary = entry
    binaries = _required_binaries(language)
    missing = [binary for binary in binaries if shutil.which(binary) is None]
    if missing:
        return EnvironmentStatus(
            language=language,
            name=name,
            ready=False,
            executable=None,
            detail=f"не найден{'ы' if len(missing) > 1 else ''}: {', '.join(missing)}",
        )
    executable = shutil.which(binaries[0])
    version = _read_version(executable, _VERSION_ARGS.get(language, ["--version"])) if with_version else None
    return EnvironmentStatus(
        language=language,
        name=name,
        ready=True,
        executable=executable,
        version=version,
        detail="" if len(binaries) == 1 else f"требуются: {', '.join(binaries)}",
    )


def environment_details(*, with_version: bool = True) -> Dict[str, Dict[str, object]]:
    """Состояние всех поддерживаемых окружений в виде словаря."""
    return {
        language: check_environment(language, with_version=with_version).to_dict()
        for language in LANGUAGE_TOOLS
    }


def preflight_report(*, with_version: bool = True) -> str:
    """Текстовая таблица состояния окружений."""
    lines = ["Preflight (исполнение кода):"]
    for language, (name, binary) in LANGUAGE_TOOLS.items():
        status = check_environment(language, with_version=with_version)
        if status.ready:
            state = f"READY ({status.version})" if status.version else "READY"
        else:
            state = "NOT INSTALLED"
        lines.append(f"  {name:<18} {state:<34} ({binary})")
    return "\n".join(lines)


def log_preflight() -> Dict[str, bool]:
    """Пишет состояние инструментов в лог и возвращает словарь статусов."""
    status = tool_status()
    for line in preflight_report().splitlines():
        log.info(line)
    missing = [lang for lang, ready in status.items() if not ready]
    if missing:
        log.warning(
            "Нет инструментов для языков: %s. Задачи этих языков будут исключены "
            "из запуска (не считаются ошибками модели).",
            ", ".join(sorted(missing)),
        )
    return status
