import logging
import random
import re
from typing import Dict, Any, List, Optional

from baselogic.core.generated_case import VerificationResult
from baselogic.core.isolated_runner import run_code
from baselogic.tests.abstract_test_generator import AbstractTestGenerator

log = logging.getLogger(__name__)


class CodeGenTestGenerator(AbstractTestGenerator):
    # Лимиты изолированного исполнения кода модели.
    EXEC_TIMEOUT_S = 20.0
    EXEC_MEMORY_MB = 512
    EXEC_MAX_OUTPUT_BYTES = 64 * 1024

    """
    Генератор тестов на написание Python-кода.

    УЛУЧШЕНИЯ:
    - Надёжное многоступенчатое извлечение кода
    - Безопасное выполнение с ограничениями
    - Корректная обработка AssertionError (исправлена опечатка)
    - Поддержка множественных блоков кода
    - Детальная диагностика при ошибках
    """

    # Безопасный набор builtins для exec()

    def generate(self) -> Dict[str, Any]:
        tasks = [
            {
                "name": "find_max",
                "docstring": (
                    "находит максимальное значение в списке чисел."
                ),
                "tests": [
                    "assert find_max([1, 2, 3, 4, 5]) == 5",
                    "assert find_max([-1, -5, 0]) == 0",
                    "assert find_max([10]) == 10",
                ],
            },
            {
                "name": "is_palindrome",
                "docstring": (
                    "проверяет, является ли строка палиндромом "
                    "(учитывая только буквы, игнорируя регистр, "
                    "пробелы и пунктуацию)."
                ),
                "tests": [
                    "assert is_palindrome('radar') == True",
                    "assert is_palindrome('hello') == False",
                    "assert is_palindrome('A man a plan a canal Panama') == True",
                    "assert is_palindrome('') == True",
                    "assert is_palindrome('!!!') == True",
                    "assert is_palindrome('a') == True",
                ],
            },
            {
                "name": "flatten_list",
                "docstring": (
                    "рекурсивно выравнивает вложенный список "
                    "произвольной глубины в плоский список."
                ),
                "tests": [
                    "assert flatten_list([1, [2, 3], [4, [5, 6]]]) == [1, 2, 3, 4, 5, 6]",
                    "assert flatten_list([]) == []",
                    "assert flatten_list([1, 2, 3]) == [1, 2, 3]",
                    "assert flatten_list([[[[1]]]]) == [1]",
                ],
            },
            {
                "name": "count_vowels",
                "docstring": (
                    "считает количество гласных букв (a, e, i, o, u) "
                    "в строке, игнорируя регистр."
                ),
                "tests": [
                    "assert count_vowels('hello') == 2",
                    "assert count_vowels('AEIOU') == 5",
                    "assert count_vowels('bcdfg') == 0",
                    "assert count_vowels('') == 0",
                    "assert count_vowels('Python Programming') == 4",
                ],
            },
        ]
        task = random.choice(tasks)

        prompt = (
            "Ты — AI-ассистент, который пишет код на Python.\n"
            "Твоя задача — вернуть ТОЛЬКО блок кода внутри "
            "```python ... ```, без каких-либо объяснений.\n\n"
            "--- ПРИМЕР ЗАПРОСА ---\n"
            "Напиши функцию на Python с именем `add`, которая "
            "складывает два числа.\n\n"
            "--- ПРИМЕР ОТВЕТА ---\n"
            "```python\n"
            "def add(a, b):\n"
            "    return a + b\n"
            "```\n\n"
            "--- ТВОЯ ЗАДАЧА ---\n"
            f"Напиши функцию на Python с именем `{task['name']}`, "
            f"которая {task['docstring']}\n\n"
            "Верни ТОЛЬКО код в блоке ```python ... ```."
        )

        return {
            'prompt': prompt,
            'expected_output': {
                'function_name': task['name'],
                'tests': task['tests'],
            },
        }

    def verify(
            self, llm_output: str, expected_output: Any
    ) -> Dict[str, Any]:
        """
        Верифицирует сгенерированный LLM Python-код.

        Этапы:
        1. Извлечение кода из ответа (многоступенчатое)
        2. Санитизация (замена типографских символов)
        3. Исполнение кода и доверенных assert-тестов в изолированном процессе

        Код модели больше не исполняется в процессе теста: вердикт считает
        исполнитель по коду возврата и одноразовому маркеру, который печатает
        только доверенный хвост с тестами.
        """
        func_name = expected_output['function_name']
        tests = expected_output['tests']

        # --- ЭТАП 1: Извлечение кода ---
        code, extraction_method = self._extract_python_code(llm_output)

        if code is None:
            return VerificationResult.failed(
                'Блок Python-кода не найден в ответе',
                diagnostics={
                    'error': 'Блок Python-кода не найден в ответе',
                    'extraction_method': extraction_method,
                    'raw_output_preview': llm_output[:500],
                },
            ).to_verify_dict()

        log.debug("Извлечённый код (метод: %s):\n%s", extraction_method, code)

        # --- ЭТАП 2: Санитизация ---
        code = self._sanitize_python_code(code)

        # --- ЭТАП 3: Исполнение в изолированном процессе ---
        outcome = run_code(
            "python",
            code,
            test_code=self._build_trusted_tail(tests, func_name),
            timeout_s=self.EXEC_TIMEOUT_S,
            memory_mb=self.EXEC_MEMORY_MB,
            max_output_bytes=self.EXEC_MAX_OUTPUT_BYTES,
        )
        diagnostics = {
            "extraction_method": extraction_method,
            "function_name": func_name,
            "execution_status": outcome.status,
                        "execution_backend": outcome.backend,
                        "isolation_level": outcome.isolation,
                        "unsafe_execution": outcome.unsafe,
            "backend": outcome.backend,
            "duration_ms": outcome.duration_ms,
            "stdout_preview": outcome.stdout[:300],
            "stderr_preview": outcome.stderr[-800:],
            "tests_total": len(tests),
            "code_preview": code[:500],
        }

        if outcome.is_environment_problem():
            return VerificationResult.infra_error(
                outcome.message or outcome.status,
                diagnostics=diagnostics,
            ).to_verify_dict()

        if outcome.is_ok():
            return VerificationResult.passed(
                diagnostics={
                    'status': f'Все тесты пройдены ({len(tests)}/{len(tests)})',
                    **diagnostics,
                }
            ).to_verify_dict()

        error_text = (outcome.stderr or outcome.message or outcome.status).strip()
        return VerificationResult.failed(
            f"код не прошёл проверку ({outcome.status})",
            diagnostics={
                'error': 'Ошибка выполнения кода',
                'exception_type': outcome.status,
                'exception_message': error_text[-500:],
                **diagnostics,
            },
        ).to_verify_dict()

    @staticmethod
    def _build_trusted_tail(tests: List[str], func_name: str) -> str:
        """
        Доверенный хвост: алиас функции модели под ожидаемым именем и assert-тесты.

        Тесты берутся из набора задач, а не из ответа модели, поэтому подменить
        проверку через вывод модели нельзя.
        """
        alias = (
            f"if {func_name!r} not in globals():\n"
            f"    for _bc_name, _bc_value in list(globals().items()):\n"
            f"        if callable(_bc_value) and not _bc_name.startswith('_'):\n"
            f"            globals()[{func_name!r}] = _bc_value\n"
            f"            break\n"
        )
        body = "\n".join(tests)
        return f"{alias}\n{body}\n"

    # ==================================================================
    #  Вспомогательные методы
    # ==================================================================

    def _extract_python_code(
            self, llm_output: str
    ) -> tuple[Optional[str], str]:
        """
        Многоступенчатое извлечение Python-кода из ответа LLM.

        Стратегии (по приоритету):
        1. ```python ... ```
        2. ```py ... ```
        3. ``` ... ``` (без указания языка, с валидацией)
        4. Прямой поиск def ...

        Returns:
            (код или None, метод_извлечения)
        """
        # Предварительная очистка
        cleaned = self._cleanup_llm_response(llm_output)

        # Стратегия 1: ```python
        pattern = r'```python\s*\n(.*?)```'
        matches = re.findall(pattern, cleaned, flags=re.DOTALL)
        if matches:
            # Берём самый длинный блок (обычно самый полный)
            code = max(matches, key=len).strip()
            if self._looks_like_python(code):
                return code, "markdown_python"

        # Стратегия 2: ```py
        pattern = r'```py\s*\n(.*?)```'
        matches = re.findall(pattern, cleaned, flags=re.DOTALL)
        if matches:
            code = max(matches, key=len).strip()
            if self._looks_like_python(code):
                return code, "markdown_py"

        # Стратегия 3: ``` ... ``` (любой язык или без указания)
        pattern = r'```(?:\w*)\s*\n(.*?)```'
        matches = re.findall(pattern, cleaned, flags=re.DOTALL)
        if matches:
            # Фильтруем: оставляем только блоки, похожие на Python
            python_blocks = [
                m.strip() for m in matches if self._looks_like_python(m)
            ]
            if python_blocks:
                code = max(python_blocks, key=len)
                return code, "markdown_generic"

        # Стратегия 4: Прямой поиск def (fallback)
        # Ищем от первого def до конца осмысленного кода
        def_match = re.search(
            r'(def\s+\w+\s*\(.*?\).*)',
            cleaned,
            flags=re.DOTALL,
        )
        if def_match:
            code = def_match.group(1).strip()
            # Обрезаем после двойного переноса строки + текста
            # (обычно за кодом идёт объяснение)
            lines = code.split('\n')
            code_lines = []
            empty_line_count = 0
            for line in lines:
                if line.strip() == '':
                    empty_line_count += 1
                    if empty_line_count >= 2:
                        break
                    code_lines.append(line)
                else:
                    empty_line_count = 0
                    # Если строка не имеет отступа и не начинается с def/class/import/@
                    # — вероятно, это уже текст, а не код
                    if (
                            not line.startswith((' ', '\t'))
                            and not line.startswith(('def ', 'class ', 'import ', 'from ', '@', '#'))
                            and len(code_lines) > 2
                    ):
                        break
                    code_lines.append(line)

            code = '\n'.join(code_lines).strip()
            if len(code) > 20 and 'def ' in code:
                return code, "direct_def_search"

        return None, "extraction_failed"

    def _looks_like_python(self, code: str) -> bool:
        """Эвристическая проверка: похож ли текст на Python-код."""
        if not code or len(code.strip()) < 10:
            return False

        python_indicators = [
            'def ', 'return ', 'import ', 'from ', 'class ',
            'if ', 'for ', 'while ', 'elif ', 'else:',
            'lambda ', 'yield ', 'with ', 'try:', 'except ',
        ]
        score = sum(1 for ind in python_indicators if ind in code)
        return score >= 1  # Хотя бы один индикатор

    def _sanitize_python_code(self, code: str) -> str:
        """
        Замена типографских Unicode-символов на стандартные.
        Критически важно для exec().
        """
        replacements = {
            '\u2014': '-',   # EM DASH
            '\u2013': '-',   # EN DASH
            '\u2018': "'",   # LEFT SINGLE QUOTE
            '\u2019': "'",   # RIGHT SINGLE QUOTE
            '\u201a': "'",   # SINGLE LOW-9 QUOTE
            '\u201c': '"',   # LEFT DOUBLE QUOTE
            '\u201d': '"',   # RIGHT DOUBLE QUOTE
            '\u201e': '"',   # DOUBLE LOW-9 QUOTE
            '\u2026': '...', # HORIZONTAL ELLIPSIS
            '\u00a0': ' ',   # NO-BREAK SPACE
            '\u200b': '',    # ZERO WIDTH SPACE
            '\u200c': '',    # ZERO WIDTH NON-JOINER
            '\u200d': '',    # ZERO WIDTH JOINER
            '\ufeff': '',    # BOM
        }
        for old, new in replacements.items():
            code = code.replace(old, new)

        # Удаляем trailing whitespace (может ломать отступы)
        lines = code.split('\n')
        cleaned_lines = [line.rstrip() for line in lines]
        return '\n'.join(cleaned_lines)
