"""
Preflight-проверка инструментов, нужных для исполнения сгенерированного кода.

Смысл: отсутствие компилятора или рантайма — это ошибка инфраструктуры, а не
ошибка модели. Такие задачи не должны ни запускаться, ни засчитываться как
провал. Проверка вызывается до старта бенчмарка и логируется в отчёт прогона.
"""

from __future__ import annotations

import logging
import shutil
import sys
from typing import Dict

log = logging.getLogger(__name__)

# Язык задачи -> (человеческое имя инструмента, искомый исполняемый файл)
LANGUAGE_TOOLS: Dict[str, tuple[str, str]] = {
    "python": ("Python", sys.executable),
    "javascript": ("Node.js", "node"),
    "typescript": ("TypeScript (tsc)", "tsc"),
    "java": ("Java", "java"),
    "kotlin": ("Kotlin (kotlinc)", "kotlinc"),
}


def tool_status() -> Dict[str, bool]:
    """Доступность инструментов по языкам задач."""
    status: Dict[str, bool] = {}
    for language, (_name, binary) in LANGUAGE_TOOLS.items():
        # sys.executable всегда существует как путь, но проверяем наличие файла
        status[language] = shutil.which(binary) is not None
    return status


def language_ready(language: str) -> bool:
    """Готов ли рантайм/компилятор для языка задачи."""
    entry = LANGUAGE_TOOLS.get(language)
    if entry is None:
        return False
    return shutil.which(entry[1]) is not None


def preflight_report() -> str:
    """Текстовая таблица состояния инструментов."""
    lines = ["Preflight (исполнение кода):"]
    for language, (name, binary) in LANGUAGE_TOOLS.items():
        ready = language_ready(language)
        state = "READY" if ready else "NOT INSTALLED"
        lines.append(f"  {name:<18} {state:<14} ({binary})")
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
