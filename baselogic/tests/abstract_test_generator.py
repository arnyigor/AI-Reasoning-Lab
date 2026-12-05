import re
from abc import ABC, abstractmethod
from typing import Dict, Any, Optional, Tuple

from baselogic.core.jvm_runner import JVMRunner, JVMRunnerError


class AbstractTestGenerator(ABC):
    """
    Абстрактный базовый класс ("контракт") для всех генераторов тестов.
    """

    _INVISIBLE_CHARS_RE = re.compile(r"[\u200b-\u200f\u2060\ufeff]")
    _THINK_BLOCK_RE = re.compile(r"<think\b[^>]*>.*?</think>", flags=re.DOTALL | re.IGNORECASE)
    _THINKING_BLOCK_RE = re.compile(r"<thinking\b[^>]*>.*?</thinking>", flags=re.DOTALL | re.IGNORECASE)
    _OPEN_THINK_TAIL_RE = re.compile(r"<think\b[^>]*>.*$", flags=re.DOTALL | re.IGNORECASE)
    _OPEN_THINKING_TAIL_RE = re.compile(r"<thinking\b[^>]*>.*$", flags=re.DOTALL | re.IGNORECASE)

    # Базовый seed набора задач. Генераторы, которым нужна воспроизводимость,
    # строят собственный RNG от (seed, индекс кейса) и не используют глобальный random.
    DEFAULT_SEED = 42

    def __init__(self, test_id: str, seed: Optional[int] = None):
        self.test_id = test_id
        self.seed = self.DEFAULT_SEED if seed is None else int(seed)
        self._case_index = 0

    def parse_llm_output(self, llm_raw_output: str) -> Dict[str, str]:
        """
        Извлекает структурированный ответ из "сырого" вывода LLM.
        Каждый дочерний класс должен реализовать свою логику парсинга.

        Args:
            llm_raw_output: Полный, необработанный текстовый ответ от модели.

        Returns:
            Словарь со структурированным результатом. Должен содержать как минимум
            ключ 'answer' для передачи в verify().
            Пример: {'answer': 'Елена', 'thinking_log': 'Все рассуждения модели...'}
        """
        clean_answer = self._cleanup_llm_response(llm_raw_output)
        return {
            "answer": clean_answer,
            "thinking_log": llm_raw_output
        }

    @abstractmethod
    def generate(self) -> Dict[str, Any]:
        """
        Генерирует тестовый сценарий с промптом и ожидаемым результатом.
        """
        pass

    @abstractmethod
    def verify(self, llm_output: str, expected_output: Any) -> Dict[str, Any]:
        """
        Проверяет ответ модели на соответствие ожиданиям.

        Args:
            llm_output: Полный текстовый ответ от модели (может содержать thinking и т.д.)
            expected_output: Ожидаемый результат из self.generate().

        Returns:
            Dict с результатами валидации, включая:
            - is_correct: Boolean - прошел ли тест
            - details: Dict с детальной информацией о валидации
        """
        pass

    def _cleanup_llm_response(self, llm_output: str) -> str:
        """
        Общий вспомогательный метод для очистки ответа модели от "шума".

        Важно:
        - НЕ удаляет '_' внутри идентификаторов
        - умеет удалять как закрытые, так и незакрытые <think>/<thinking> блоки
        - убирает markdown-обертки более безопасно, чем глобальная замена символов
        """
        if not isinstance(llm_output, str):
            return ""

        clean_output = llm_output
        clean_output = self._INVISIBLE_CHARS_RE.sub("", clean_output)

        # 1. Удаляем блоки <think>...</think> и <thinking>...</thinking>
        clean_output = self._THINK_BLOCK_RE.sub("", clean_output)
        clean_output = self._THINKING_BLOCK_RE.sub("", clean_output)

        # Если think-блок не закрыт, удаляем хвост от него до конца.
        clean_output = self._OPEN_THINK_TAIL_RE.sub("", clean_output)
        clean_output = self._OPEN_THINKING_TAIL_RE.sub("", clean_output)

        # 2. Извлекаем содержимое из <response>...</response>
        response_match = re.search(
            r"<response>(.*?)</response>",
            clean_output,
            flags=re.DOTALL | re.IGNORECASE
        )
        if response_match:
            clean_output = response_match.group(1).strip()

        # 3. Удаляем служебные токены
        stop_tokens = [
            r"</s>.*$",
            r"<\|eot_id\|>.*$",
            r"<\|endoftext\|>.*$",
            r"<\|im_start\|>",
            r"<\|im_end\|>",
            r"<s>",
        ]
        for token in stop_tokens:
            clean_output = re.sub(token, "", clean_output, flags=re.DOTALL | re.IGNORECASE)

        # Удаляем префикс assistant только в начале строки/сообщения,
        # а не во всем тексте, чтобы не ломать обычный контент.
        clean_output = re.sub(
            r"^\s*assistant\s*[:：-]?\s*",
            "",
            clean_output,
            flags=re.IGNORECASE
        )

        # 4. Останавливаемся на повторяющемся/сбитом контенте
        clean_output = re.sub(r"»\s*,\s*.*$", "", clean_output, flags=re.DOTALL)

        # 5. Аккуратно убираем markdown-обертки, не ломая идентификаторы с '_'
        clean_output = self._strip_markdown_wrappers(clean_output)

        return clean_output.strip()

    def _strip_markdown_wrappers(self, text: str) -> str:
        """
        Снимает markdown-оформление максимально безопасно:
        - удаляет fenced code markers ```...```
        - удаляет inline backticks
        - удаляет *italic*, **bold**, ~~strike~~
        - удаляет _italic_ и __bold__ только когда это реально markdown,
          а не часть идентификатора типа config_9464.yml
        """
        if not text:
            return text

        # Удаляем строки с fenced code markers
        text = re.sub(r"^\s*```[^\n]*\n?", "", text, flags=re.MULTILINE)
        text = re.sub(r"^\s*```\s*$", "", text, flags=re.MULTILINE)

        # Удаляем inline backticks
        text = text.replace("`", "")

        # Удаляем markdown-выделения безопасно (только как обертки)
        wrapper_patterns = [
            (r"(?<!\w)\*\*([^\n]+?)\*\*(?!\w)", r"\1"),
            (r"(?<!\w)\*([^\n]+?)\*(?!\w)", r"\1"),
            (r"(?<!\w)__([^\n]+?)__(?!\w)", r"\1"),
            (r"(?<!\w)_([^\n]+?)_(?!\w)", r"\1"),
            (r"(?<!\w)~~([^\n]+?)~~(?!\w)", r"\1"),
        ]
        for pattern, repl in wrapper_patterns:
            text = re.sub(pattern, repl, text)

        return text

    def _sanitize_code(self, code: str) -> str:
        """Замена типографских Unicode-символов на стандартные программные."""
        replacements = {
            chr(0x2014): "-",    # EM DASH → HYPHEN-MINUS
            chr(0x2013): "-",    # EN DASH → HYPHEN-MINUS
            chr(0x2018): "'",    # LEFT SINGLE QUOTATION MARK → APOSTROPHE
            chr(0x2019): "'",    # RIGHT SINGLE QUOTATION MARK → APOSTROPHE
            chr(0x201A): "'",    # SINGLE LOW-9 QUOTATION MARK → APOSTROPHE
            chr(0x201C): '"',    # LEFT DOUBLE QUOTATION MARK → QUOTATION MARK
            chr(0x201D): '"',    # RIGHT DOUBLE QUOTATION MARK → QUOTATION MARK
            chr(0x201E): '"',    # DOUBLE LOW-9 QUOTATION MARK → QUOTATION MARK
            chr(0x2026): "...",  # HORIZONTAL ELLIPSIS → THREE DOTS
            chr(0x00A0): " ",    # NO-BREAK SPACE → SPACE
        }
        for old, new in replacements.items():
            code = code.replace(old, new)

        code = self._INVISIBLE_CHARS_RE.sub("", code)
        return code

    def _extract_kotlin_code(self, llm_output: str) -> Tuple[bool, str, str]:
        """
        Многоступенчатое извлечение Kotlin-кода из вывода LLM.

        Returns:
            (успех, код_или_сообщение_об_ошибке, метод_извлечения)
        """
        # ЭТАП 1: Санитизация ПЕРЕД извлечением (критично!)
        cleaned = self._sanitize_code(llm_output)

        # Удаляем <think>/<thinking> блоки, включая незакрытые хвосты
        cleaned = self._THINK_BLOCK_RE.sub("", cleaned)
        cleaned = self._THINKING_BLOCK_RE.sub("", cleaned)
        cleaned = self._OPEN_THINK_TAIL_RE.sub("", cleaned)
        cleaned = self._OPEN_THINKING_TAIL_RE.sub("", cleaned)

        # Извлекаем из <response> если есть
        response_match = re.search(
            r"<response>(.*?)</response>",
            cleaned,
            flags=re.DOTALL | re.IGNORECASE
        )
        if response_match:
            cleaned = response_match.group(1).strip()

        # Удаляем служебные токены
        stop_tokens = [r"</s>.*$", r"<\|eot_id\|>.*$", r"<\|endoftext\|>.*$"]
        for token in stop_tokens:
            cleaned = re.sub(token, "", cleaned, flags=re.DOTALL | re.IGNORECASE)

        # ЭТАП 2: Извлечение кода

        # Стратегия 1: Markdown блок с указанием языка kotlin
        pattern1 = r"```kotlin\s*\n(.*?)```"
        match = re.search(pattern1, cleaned, flags=re.DOTALL | re.IGNORECASE)
        if match:
            code = match.group(1).strip()
            if len(code) > 20 and "fun " in code:
                return True, code, "markdown_with_kotlin_tag"

        # Стратегия 2: Любой markdown блок без указания языка
        pattern2 = r"```\s*\n(.*?)```"
        matches = re.findall(pattern2, cleaned, flags=re.DOTALL)
        for code in matches:
            code = code.strip()
            kotlin_keywords = ["fun ", "val ", "var ", "import ", "class ", "object "]
            if any(kw in code for kw in kotlin_keywords) and len(code) > 20:
                return True, code, "markdown_generic_with_validation"

        # Стратегия 3: Markdown блок с произвольным языковым тегом
        pattern3 = r"```[A-Za-z0-9_+\-]*\s*\n(.*?)```"
        matches = re.findall(pattern3, cleaned, flags=re.DOTALL)
        for code in matches:
            code = code.strip()
            kotlin_keywords = ["fun ", "val ", "var ", "import ", "class ", "object "]
            if any(kw in code for kw in kotlin_keywords) and len(code) > 20:
                return True, code, "markdown_with_any_lang_tag"

        # Стратегия 4: Прямой поиск функций (fallback)
        func_match = re.search(
            r"((?:import\s+[^\n]+\n)*\s*fun\s+\w+.*)",
            cleaned,
            flags=re.DOTALL
        )
        if func_match:
            code = func_match.group(1).strip()
            if "fun main" in code and len(code) > 20:
                return True, code, "direct_function_search"

        # Провал: ничего не найдено
        preview = cleaned[:500].replace("\n", "\\n")
        return False, f"Код не найден. Превью: {preview}", "extraction_failed"

    def execute_kotlin_code(self, code: str, args: Optional[list[str]] = None) -> Dict[str, Any]:
        """
        Выполняет Kotlin-код через JVMRunner.
        """
        try:
            runner = JVMRunner()
            output = runner.run_kotlin_code(kotlin_source=code, args=args)
            return {"success": True, "output": output}
        except JVMRunnerError as exc:
            return {
                "success": False,
                "error": f"Ошибка выполнения JVM: {exc}"
            }
        except Exception as e:
            return {
                "success": False,
                "error": f"Неожиданная ошибка при запуске кода: {e}"
            }