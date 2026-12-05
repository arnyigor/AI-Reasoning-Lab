"""
Парсер логов llama.cpp / LM Studio для извлечения performance метрик.

Формат логов llama.cpp:
    slot print_timing: id 0 | task 62035 |
    prompt eval time = 9261.52 ms / 19055 tokens ( 0.49 ms per token, 2057.44 tokens per second)
    eval time = 34436.76 ms / 2267 tokens ( 15.19 ms per token, 65.83 tokens per second)
    total time = 43698.28 ms / 21322 tokens

Использование:
    parser = LlamaCppLogParser()
    metrics = parser.parse_log_lines(log_lines)
    # или
    metrics = parser.parse_log_file("/path/to/server.log")
"""

import re
import logging
from pathlib import Path
from typing import Dict, Any, List, Optional

log = logging.getLogger(__name__)


class LlamaCppLogParser:
    """
    Парсер логов llama.cpp server для извлечения таймингов.

    Поддерживает форматы:
    - llama.cpp server stdout/stderr
    - LM Studio logs (совместимы с llama.cpp)
    """

    # Регулярные выражения для парсинга
    SLOT_TIMING_PATTERN = re.compile(
        r"slot print_timing:\s*id\s+(\d+)\s*\|\s*task\s+(\d+)\s*\|"
    )

    PROMPT_EVAL_PATTERN = re.compile(
        r"prompt eval time\s*=\s*([\d.]+)\s*ms\s*/\s*(\d+)\s*tokens\s*\(\s*([\d.]+)\s*ms per token,\s*([\d.]+)\s*tokens per second\)"
    )

    EVAL_PATTERN = re.compile(
        r"eval time\s*=\s*([\d.]+)\s*ms\s*/\s*(\d+)\s*tokens\s*\(\s*([\d.]+)\s*ms per token,\s*([\d.]+)\s*tokens per second\)"
    )

    TOTAL_PATTERN = re.compile(r"total time\s*=\s*([\d.]+)\s*ms\s*/\s*(\d+)\s*tokens")

    def __init__(self):
        self.last_slot_id: Optional[int] = None
        self.last_task_id: Optional[int] = None

    def parse_log_lines(self, lines: List[str]) -> Optional[Dict[str, Any]]:
        """
        Парсит список строк логов и возвращает метрики последнего найденного блока.

        Returns:
            Dict с ключами:
                - slot_id: int
                - task_id: int
                - prompt_eval_time_ms: float
                - prompt_eval_tokens: int
                - prompt_ms_per_token: float
                - prompt_tps: float
                - eval_time_ms: float
                - eval_tokens: int
                - eval_ms_per_token: float
                - eval_tps: float
                - total_time_ms: float
                - total_tokens: int
            None если тайминги не найдены
        """
        metrics = None

        for line in lines:
            line = line.strip()
            if not line:
                continue

            # Проверяем начало нового блока таймингов
            slot_match = self.SLOT_TIMING_PATTERN.search(line)
            if slot_match:
                # Сохраняем предыдущие метрики если есть
                if metrics:
                    pass  # Будем перезаписывать, берем последние

                metrics = {
                    "slot_id": int(slot_match.group(1)),
                    "task_id": int(slot_match.group(2)),
                }
                self.last_slot_id = metrics["slot_id"]
                self.last_task_id = metrics["task_id"]
                continue

            if metrics is None:
                continue

            # Парсим prompt eval
            prompt_match = self.PROMPT_EVAL_PATTERN.search(line)
            if prompt_match:
                metrics.update(
                    {
                        "prompt_eval_time_ms": float(prompt_match.group(1)),
                        "prompt_eval_tokens": int(prompt_match.group(2)),
                        "prompt_ms_per_token": float(prompt_match.group(3)),
                        "prompt_tps": float(prompt_match.group(4)),
                    }
                )
                continue

            # Парсим eval (generation)
            eval_match = self.EVAL_PATTERN.search(line)
            if eval_match:
                metrics.update(
                    {
                        "eval_time_ms": float(eval_match.group(1)),
                        "eval_tokens": int(eval_match.group(2)),
                        "eval_ms_per_token": float(eval_match.group(3)),
                        "eval_tps": float(eval_match.group(4)),
                    }
                )
                continue

            # Парсим total
            total_match = self.TOTAL_PATTERN.search(line)
            if total_match:
                metrics.update(
                    {
                        "total_time_ms": float(total_match.group(1)),
                        "total_tokens": int(total_match.group(2)),
                    }
                )
                continue

        return metrics

    def parse_log_file(self, filepath: str) -> Optional[Dict[str, Any]]:
        """
        Парсит файл логов и возвращает метрики последнего найденного блока.

        Args:
            filepath: Путь к файлу логов

        Returns:
            Dict с метриками или None
        """
        path = Path(filepath)
        if not path.exists():
            log.warning(f"Файл логов не найден: {filepath}")
            return None

        try:
            with open(path, "r", encoding="utf-8") as f:
                lines = f.readlines()
            return self.parse_log_lines(lines)
        except Exception as e:
            log.error(f"Ошибка чтения файла логов {filepath}: {e}")
            return None

    def parse_log_text(self, text: str) -> Optional[Dict[str, Any]]:
        """
        Парсит текст логов (многострочную строку).

        Args:
            text: Текст логов

        Returns:
            Dict с метриками или None
        """
        lines = text.split("\n")
        return self.parse_log_lines(lines)

    def to_standard_format(self, metrics: Dict[str, Any]) -> Dict[str, Any]:
        """
        Конвертирует распарсенные метрики в стандартный формат для AdapterLLMClient.

        Args:
            metrics: Результат parse_log_lines/parse_log_file

        Returns:
            Dict с ключами prompt_eval_time_ms, eval_time_ms, total_time_ms, etc.
        """
        if not metrics:
            return {}

        return {
            "prompt_eval_time_ms": metrics.get("prompt_eval_time_ms"),
            "eval_time_ms": metrics.get("eval_time_ms"),
            "total_time_ms": metrics.get("total_time_ms"),
            "prompt_eval_count": metrics.get("prompt_eval_tokens"),
            "eval_count": metrics.get("eval_tokens"),
            "slot_id": metrics.get("slot_id"),
            "task_id": metrics.get("task_id"),
            "source": "llama_cpp_log",
        }


# Удобная функция для быстрого парсинга
def parse_llama_cpp_log(text: str) -> Optional[Dict[str, Any]]:
    """
    Быстрый парсинг текста логов llama.cpp.

    Args:
        text: Текст логов

    Returns:
        Dict с метриками в стандартном формате или None

    Example:
        >>> log_text = '''
        ... slot print_timing: id 0 | task 62035 |
        ... prompt eval time = 9261.52 ms / 19055 tokens ( 0.49 ms per token, 2057.44 tokens per second)
        ... eval time = 34436.76 ms / 2267 tokens ( 15.19 ms per token, 65.83 tokens per second)
        ... total time = 43698.28 ms / 21322 tokens
        ... '''
        >>> metrics = parse_llama_cpp_log(log_text)
        >>> print(metrics['prompt_eval_time_ms'])  # 9261.52
    """
    parser = LlamaCppLogParser()
    raw_metrics = parser.parse_log_text(text)
    return parser.to_standard_format(raw_metrics)
