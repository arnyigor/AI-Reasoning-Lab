"""
Тесты метрик производительности из разных провайдеров.

Фиксируют РЕАЛЬНЫЙ контракт трёх модулей:

- ``LlamaCppLogParser`` — парсинг блоков ``slot print_timing`` из лога llama.cpp.
- ``OpenAICompatibleClient.extract_metadata_from_response`` — ПЛОСКИЙ словарь:
  ``prompt_eval_count`` / ``eval_count`` / ``*_duration`` (наносекунды) /
  ``native_finish_reason``. Вложенного блока ``usage`` в результате нет.
- ``AdapterLLMClient._build_final_metrics`` — досчитывает отсутствующие токены и
  тайминги на клиенте, добавляет ``total_latency_ms`` и
  ``time_to_first_token_ms``. Нормализации в ``prompt_tps`` / ``completion_tps``
  и флага ``server_timings_available`` в адаптере нет.

Ограничение, зафиксированное characterization-тестом: блок ``timings`` внутри
``choices`` и поля ``*_time_ms`` в корне ответа клиент не читает — для них есть
отдельный путь через ``llama_cpp_log_parser``.
"""

import time
from unittest.mock import MagicMock

import pytest

from baselogic.core.llama_cpp_log_parser import LlamaCppLogParser, parse_llama_cpp_log
from baselogic.core.adapter import AdapterLLMClient
from baselogic.core.openai_client import OpenAICompatibleClient


class TestLlamaCppLogParser:
    """Тесты парсера логов llama.cpp"""

    def test_parse_complete_log_block(self):
        """Парсинг полного блока таймингов"""
        log_text = """
slot print_timing: id 0 | task 62035 |
prompt eval time = 9261.52 ms / 19055 tokens ( 0.49 ms per token, 2057.44 tokens per second)
eval time = 34436.76 ms / 2267 tokens ( 15.19 ms per token, 65.83 tokens per second)
total time = 43698.28 ms / 21322 tokens
"""
        parser = LlamaCppLogParser()
        metrics = parser.parse_log_text(log_text)

        assert metrics is not None
        assert metrics["slot_id"] == 0
        assert metrics["task_id"] == 62035
        assert metrics["prompt_eval_time_ms"] == 9261.52
        assert metrics["prompt_eval_tokens"] == 19055
        assert metrics["prompt_ms_per_token"] == 0.49
        assert metrics["prompt_tps"] == 2057.44
        assert metrics["eval_time_ms"] == 34436.76
        assert metrics["eval_tokens"] == 2267
        assert metrics["eval_ms_per_token"] == 15.19
        assert metrics["eval_tps"] == 65.83
        assert metrics["total_time_ms"] == 43698.28
        assert metrics["total_tokens"] == 21322

    def test_parse_multiple_blocks_takes_last(self):
        """При нескольких блоках берем последний"""
        log_text = """
slot print_timing: id 0 | task 1 |
prompt eval time = 1000 ms / 100 tokens ( 10.00 ms per token, 100.00 tokens per second)
eval time = 2000 ms / 50 tokens ( 40.00 ms per token, 25.00 tokens per second)
total time = 3000 ms / 150 tokens

slot print_timing: id 0 | task 2 |
prompt eval time = 2000 ms / 200 tokens ( 10.00 ms per token, 100.00 tokens per second)
eval time = 4000 ms / 100 tokens ( 40.00 ms per token, 25.00 tokens per second)
total time = 6000 ms / 300 tokens
"""
        parser = LlamaCppLogParser()
        metrics = parser.parse_log_text(log_text)

        assert metrics["task_id"] == 2
        assert metrics["prompt_eval_time_ms"] == 2000.0
        assert metrics["total_tokens"] == 300

    def test_parse_incomplete_log(self):
        """Парсинг неполного лога (только часть строк)"""
        log_text = """
slot print_timing: id 1 | task 999 |
prompt eval time = 5000 ms / 1000 tokens ( 5.00 ms per token, 200.00 tokens per second)
"""
        parser = LlamaCppLogParser()
        metrics = parser.parse_log_text(log_text)

        assert metrics is not None
        assert metrics["prompt_eval_time_ms"] == 5000.0
        assert "eval_time_ms" not in metrics  # Не распарсили

    def test_parse_empty_log(self):
        """Парсинг пустого лога"""
        parser = LlamaCppLogParser()
        metrics = parser.parse_log_text("")
        assert metrics is None

    def test_to_standard_format(self):
        """Конвертация в стандартный формат"""
        log_text = """
slot print_timing: id 0 | task 1 |
prompt eval time = 1000 ms / 100 tokens ( 10.00 ms per token, 100.00 tokens per second)
eval time = 2000 ms / 50 tokens ( 40.00 ms per token, 25.00 tokens per second)
total time = 3000 ms / 150 tokens
"""
        parser = LlamaCppLogParser()
        raw = parser.parse_log_text(log_text)
        standard = parser.to_standard_format(raw)

        assert standard["prompt_eval_time_ms"] == 1000.0
        assert standard["eval_time_ms"] == 2000.0
        assert standard["total_time_ms"] == 3000.0
        assert standard["prompt_eval_count"] == 100
        assert standard["eval_count"] == 50
        assert standard["source"] == "llama_cpp_log"

    def test_parse_llama_cpp_log_helper(self):
        """Тест вспомогательной функции"""
        log_text = """
slot print_timing: id 0 | task 1 |
prompt eval time = 1000 ms / 100 tokens ( 10.00 ms per token, 100.00 tokens per second)
eval time = 2000 ms / 50 tokens ( 40.00 ms per token, 25.00 tokens per second)
total time = 3000 ms / 150 tokens
"""
        metrics = parse_llama_cpp_log(log_text)
        assert metrics is not None
        assert metrics["prompt_eval_time_ms"] == 1000.0


class TestOpenAIMetadataExtraction:
    """Тесты извлечения метаданных из OpenAI-совместимых ответов"""

    def test_extract_openai_usage_as_flat_counts(self):
        """usage.prompt_tokens/completion_tokens -> плоские *_count"""
        client = OpenAICompatibleClient()
        response = {
            "id": "chatcmpl-123",
            "object": "chat.completion",
            "created": 1677652288,
            "model": "gpt-4",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "Hello!"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        }

        metadata = client.extract_metadata_from_response(response)

        assert metadata["prompt_eval_count"] == 10
        assert metadata["eval_count"] == 5
        assert metadata["model"] == "gpt-4"
        # Вложенного блока usage в результате нет — контракт плоский
        assert "usage" not in metadata

    def test_extract_ollama_format(self):
        """Ollama формат с наносекундами"""
        client = OpenAICompatibleClient()
        response = {
            "model": "llama2",
            "created_at": "2023-08-04T19:22:45.499127Z",
            "message": {"role": "assistant", "content": "Hi!"},
            "done": True,
            "total_duration": 5589157000,  # ns
            "load_duration": 3019292000,
            "prompt_eval_count": 26,
            "prompt_eval_duration": 116028000,  # ns
            "eval_count": 287,
            "eval_duration": 5462986000,  # ns
        }

        metadata = client.extract_metadata_from_response(response)

        assert metadata["prompt_eval_count"] == 26
        assert metadata["eval_count"] == 287
        assert metadata["total_duration"] == 5589157000
        assert metadata["prompt_eval_duration"] == 116028000
        assert metadata["eval_duration"] == 5462986000

    def test_extract_native_finish_reason_from_choice(self):
        """native_finish_reason поднимается из choices[0] на верхний уровень"""
        client = OpenAICompatibleClient()
        metadata = client.extract_metadata_from_response(
            {"choices": [{"index": 0, "native_finish_reason": "stop"}]}
        )
        assert metadata["native_finish_reason"] == "stop"

    def test_extract_empty_response(self):
        """Пустой ответ даёт пустой словарь"""
        client = OpenAICompatibleClient()
        assert client.extract_metadata_from_response({}) == {}

    def test_llama_cpp_timings_not_extracted(self):
        """Текущее ограничение: блок timings в choice клиентом не читается.

        Это characterization-тест: он фиксирует, что тайминги llama.cpp нужно
        брать из лога через llama_cpp_log_parser, а не из тела ответа.
        Если клиент научится их читать — этот тест должен быть обновлён.
        """
        client = OpenAICompatibleClient()
        response = {
            "id": "chatcmpl-xxx",
            "model": "llama-7b",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "Test"},
                    "finish_reason": "stop",
                    "timings": {"prompt_eval_time_ms": 1000.0, "eval_time_ms": 2000.0},
                }
            ],
            "prompt_eval_time_ms": 1500.0,
            "eval_time_ms": 2500.0,
        }

        metadata = client.extract_metadata_from_response(response)

        assert "prompt_eval_time_ms" not in metadata
        assert "eval_time_ms" not in metadata


class TestAdapterMetricsBuilding:
    """Тесты сборки финальных метрик в адаптере"""

    @pytest.fixture
    def mock_adapter(self):
        """Создаем мок адаптера"""
        mock_client = MagicMock()
        mock_client.model = "test-model"

        adapter = AdapterLLMClient(mock_client, {"name": "test-model"})
        return adapter

    def test_ollama_ns_timings_passthrough(self, mock_adapter):
        """Серверные тайминги в наносекундах переносятся без пересчёта"""
        server_metadata = {
            "prompt_eval_count": 100,
            "prompt_eval_duration": 500_000_000,  # 500ms в наносекундах
            "eval_count": 50,
            "eval_duration": 2_000_000_000,  # 2000ms
            "total_duration": 2_500_000_000,  # 2500ms
        }

        end_time = time.perf_counter()
        metrics = mock_adapter._build_final_metrics(
            server_metadata=server_metadata,
            prompt_token_count=100,
            final_response_str="test response",
            start_time=end_time - 3.0,
            ttft_time=end_time - 2.5,
            end_time=end_time,
        )

        assert metrics["prompt_eval_count"] == 100
        assert metrics["eval_count"] == 50
        assert metrics["prompt_eval_duration"] == 500_000_000
        assert metrics["eval_duration"] == 2_000_000_000
        assert metrics["total_duration"] == 2_500_000_000
        # Клиентские метрики полного цикла добавляются всегда
        assert metrics["total_latency_ms"] == pytest.approx(3000.0, abs=1.0)
        assert metrics["time_to_first_token_ms"] == pytest.approx(500.0, abs=1.0)

    def test_client_timings_fallback(self, mock_adapter):
        """Когда сервер не дал таймингов, они считаются по клиентским замерам"""
        start = time.perf_counter()
        ttft = start + 0.02
        end = ttft + 0.03

        metrics = mock_adapter._build_final_metrics(
            server_metadata={},
            prompt_token_count=10,
            final_response_str="test response with some text",
            start_time=start,
            ttft_time=ttft,
            end_time=end,
        )

        assert metrics["prompt_eval_duration"] == pytest.approx(20_000_000, abs=2_000_000)
        assert metrics["eval_duration"] == pytest.approx(30_000_000, abs=2_000_000)
        assert metrics["total_duration"] == pytest.approx(50_000_000, abs=2_000_000)
        assert metrics["load_duration"] == 0
        assert metrics["total_latency_ms"] == pytest.approx(50.0, abs=2.0)
        assert metrics["time_to_first_token_ms"] == pytest.approx(20.0, abs=2.0)

    def test_no_ttft_puts_whole_latency_into_prompt(self, mock_adapter):
        """Без TTFT вся длительность списывается на prompt, eval_duration = 0"""
        start = time.perf_counter()
        end = start + 0.05

        metrics = mock_adapter._build_final_metrics(
            server_metadata={},
            prompt_token_count=10,
            final_response_str="test response",
            start_time=start,
            ttft_time=None,
            end_time=end,
        )

        assert metrics["prompt_eval_duration"] == metrics["total_duration"]
        assert metrics["eval_duration"] == 0
        assert metrics["time_to_first_token_ms"] == pytest.approx(
            metrics["total_latency_ms"], abs=0.01
        )

    def test_token_heuristic_fallback(self, mock_adapter):
        """Токены без данных сервера считаются клиентской эвристикой"""
        now = time.perf_counter()
        metrics = mock_adapter._build_final_metrics(
            server_metadata={},
            prompt_token_count=10,
            final_response_str="test response",  # 13 символов
            start_time=now,
            ttft_time=None,
            end_time=now,
        )

        assert metrics["prompt_eval_count"] == 10  # из prompt_token_count
        # Эвристика len/4 + 1: 13/4 + 1 = 4.25 -> 4
        assert metrics["eval_count"] == mock_adapter._count_tokens_client("test response")
        assert metrics["eval_count"] == 4

    def test_invariant_keys_always_present(self, mock_adapter):
        """Ключи, которые адаптер добавляет независимо от ответа сервера"""
        invariant = {
            "prompt_eval_count",
            "eval_count",
            "total_latency_ms",
            "time_to_first_token_ms",
        }
        now = time.perf_counter()

        for server_metadata in (
            {},
            {"prompt_eval_count": 5, "eval_count": 3},
            {
                "prompt_eval_count": 5,
                "prompt_eval_duration": 100,
                "eval_count": 3,
                "eval_duration": 200,
                "total_duration": 300,
            },
        ):
            metrics = mock_adapter._build_final_metrics(
                server_metadata=server_metadata,
                prompt_token_count=5,
                final_response_str="x",
                start_time=now,
                ttft_time=now,
                end_time=now,
            )
            missing = invariant - set(metrics.keys())
            assert not missing, f"нет ключей {missing} для {server_metadata}"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
