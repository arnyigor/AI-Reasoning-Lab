
# -*- coding: utf-8 -*-
"""
Очень сложный генератор stress-тестов на reasoning под длинным шумным контекстом.

Что проверяет:
1. Multi-hop resolution по цепочкам alias -> ref/pointer -> policy -> final value.
2. Source precedence с фильтрацией по revision / epoch / enabled-state / applicability.
3. Temporal reconstruction с авторитетностью источников, active epoch и correction events.
4. Фильтрацию конфликтующих кандидатов: staging/prod, deprecated, old snapshots, revoked pins/tokens.
5. Устойчивость к длинному и семантически близкому шуму.

Принципы:
- Задачи deliberately adversarial: в контексте несколько почти-правильных кандидатов.
- Чтобы получить верный ответ, модели нужно выполнить 6–9 логических шагов.
- Внутри данных всегда есть явные правила, чтобы ответ оставался однозначным и проверяемым.
- Ответ всегда короткий и канонический.
"""

from __future__ import annotations

import datetime as dt
import itertools
import logging
import os
import random
import re
import string
from typing import Any, Dict, List, Optional, Sequence

try:
    from baselogic.tests.abstract_test_generator import AbstractTestGenerator
except ImportError:
    class AbstractTestGenerator:
        def __init__(self, test_id: str):
            self.test_id = test_id

        def generate(self) -> Dict[str, Any]:
            raise NotImplementedError

        def verify(self, llm_output: str, expected_output: Any) -> Dict[str, Any]:
            raise NotImplementedError

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(*args: Any, **kwargs: Any) -> bool:
        return False


log = logging.getLogger(__name__)
load_dotenv()


class AdvancedReasoningTestGenerator(AbstractTestGenerator):
    """
    Очень жёсткий генератор reasoning-стресс-тестов.

    Сценарии:
    - source_precedence: приоритет источников + substitution policy + revocation fallback.
    - temporal_reconstruction: восстановление финального статуса по active epoch и correction events.
    - cluster_failover: маршрутизация endpoint по failover policy, health board и runtime override.
    - credential_rotation: выбор активного credential по slot policy, freeze_epoch и emergency pin.
    """

    TECH_BUZZWORDS = [
        "асинхронный", "деплоймент", "шардирование", "рефакторинг", "сериализация",
        "дедлок", "кэширование", "балансировка", "горутина", "оркестрация",
        "квантование", "инференс", "бэкпропагейшн", "токенизация", "эмбеддинг"
    ]

    KNOWN_SCENARIOS = (
        "source_precedence",
        "temporal_reconstruction",
        "cluster_failover",
        "credential_rotation",
    )

    def __init__(self, test_id: str, seed: int = 42):
        super().__init__(test_id)
        self.rng = random.Random(seed)

        base_time_raw = os.getenv("CST_BASE_TIME", "2026-04-21 10:00:00")
        try:
            self.base_now = dt.datetime.strptime(base_time_raw, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            self.base_now = dt.datetime(2026, 4, 21, 10, 0, 0)

        lengths_str = os.getenv("CST_CONTEXT_LENGTHS_K", "8")
        self.context_lengths = self._parse_positive_int_list(lengths_str, default=[8])

        scenarios_str = os.getenv(
            "CST_SCENARIOS",
            "source_precedence,temporal_reconstruction,cluster_failover,credential_rotation",
        )
        self.scenarios = self._parse_scenarios(scenarios_str)

        self.current_idx = 0
        self.test_plan = list(itertools.product(self.context_lengths, self.scenarios))
        self.rng.shuffle(self.test_plan)

        log.info(
            "AdvancedReasoningTest initialized: %d context sizes, %d scenarios, %d planned combinations",
            len(self.context_lengths), len(self.scenarios), len(self.test_plan)
        )

    # ------------------------------------------------------------------
    # Core utilities
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_positive_int_list(raw: str, default: Sequence[int]) -> List[int]:
        parsed: List[int] = []
        for item in raw.split(","):
            item = item.strip()
            if not item:
                continue
            try:
                value = int(item)
            except ValueError:
                continue
            if value > 0:
                parsed.append(value)
        return parsed or list(default)

    def _parse_scenarios(self, raw: str) -> List[str]:
        parsed: List[str] = []
        for item in raw.split(","):
            item = item.strip()
            if item in self.KNOWN_SCENARIOS:
                parsed.append(item)
        return parsed or list(self.KNOWN_SCENARIOS)

    def _estimate_tokens(self, text: str) -> int:
        # Для mixed RU/EN логов и конфигов этого достаточно для stress-target.
        return max(1, int(len(text) / 4.05))

    def _target_chars_for_tokens_k(self, tokens_k: int) -> int:
        return int(tokens_k * 1000 * 4.05)

    def _fmt_ts(self, minutes_ago: int) -> str:
        ts = self.base_now - dt.timedelta(minutes=minutes_ago)
        return ts.strftime("%Y-%m-%d %H:%M:%S")

    def _gen_timestamp(self, minutes_ago_min: int = 0, minutes_ago_max: int = 10000) -> str:
        if minutes_ago_min > minutes_ago_max:
            minutes_ago_min, minutes_ago_max = minutes_ago_max, minutes_ago_min
        return self._fmt_ts(self.rng.randint(minutes_ago_min, minutes_ago_max))

    def _random_suffix(self, length: int = 4) -> str:
        alphabet = string.ascii_lowercase + string.digits
        return "".join(self.rng.choice(alphabet) for _ in range(length))

    def _hex(self, length: int = 16) -> str:
        alphabet = "abcdef0123456789"
        return "".join(self.rng.choice(alphabet) for _ in range(length))

    def _cleanup_llm_response(self, text: Optional[str]) -> str:
        if not text:
            return ""

        cleaned = text
        cleaned = re.sub(r"<think>.*?</think>", " ", cleaned, flags=re.DOTALL | re.IGNORECASE)
        cleaned = re.sub(r"<thinking>.*?</thinking>", " ", cleaned, flags=re.DOTALL | re.IGNORECASE)
        cleaned = re.sub(r"</?think[^>]*>", " ", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"</?thinking[^>]*>", " ", cleaned, flags=re.IGNORECASE)
        cleaned = cleaned.replace("```text", "```").strip()

        if cleaned.startswith("```") and cleaned.endswith("```"):
            cleaned = re.sub(r"^```[a-zA-Z0-9_-]*\n?", "", cleaned)
            cleaned = re.sub(r"\n?```$", "", cleaned)

        cleaned = cleaned.strip()
        cleaned = re.sub(r"^[\s>*`'\"\[]+", "", cleaned)
        cleaned = re.sub(r"[\s<`'\">\]]+$", "", cleaned)

        lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
        if not lines:
            return ""

        # Часто сильные модели пишут reasoning и в конце одну строку с ответом.
        for candidate in reversed(lines):
            stripped = candidate.strip("`'\" ")
            if 0 < len(stripped) <= 256:
                return stripped

        return cleaned.strip("`'\" ")

    def _normalize_answer(self, text: str) -> str:
        """
        Нормализация для режима EXACT: только обёртки и пробелы.

        Раньше из строки удалялись все символы вне [a-z0-9:/._-], из-за чего
        произвольный текст вокруг ответа ("я не уверен, но возможно <url>")
        сжимался до самого ответа и давал PASS.
        """
        normalized = text.strip().strip("`'\"* \t\r\n")
        normalized = re.sub(r"\s+", " ", normalized).strip()
        normalized = normalized.rstrip(".,;!")
        return normalized.lower()

    def _insert_puzzle(self, noise_blocks: List[str], puzzle_parts: List[str]) -> str:
        if not noise_blocks:
            return "\n\n".join(puzzle_parts)

        max_pos = len(noise_blocks)
        if len(puzzle_parts) >= max_pos:
            merged = list(noise_blocks)
            merged.extend(puzzle_parts)
            return "\n\n".join(merged)

        positions = sorted(self.rng.sample(range(max_pos + 1), len(puzzle_parts)))
        merged = list(noise_blocks)
        offset = 0
        for pos, part in zip(positions, puzzle_parts):
            merged.insert(pos + offset, part)
            offset += 1
        return "\n\n".join(merged)

    def _validate_case(self, prompt: str, puzzle: Dict[str, Any], metadata: Dict[str, Any]) -> None:
        answer = str(puzzle["answer"])
        if not answer:
            raise ValueError("Generated empty answer")
        if answer not in prompt:
            raise ValueError("Expected answer is not present in prompt")
        if "ВОПРОС:" not in prompt:
            raise ValueError("Prompt is missing the question block")
        if metadata.get("scenario") not in self.KNOWN_SCENARIOS:
            raise ValueError("Unknown scenario in metadata")
        if self._estimate_tokens(prompt) < 500:
            raise ValueError("Prompt unexpectedly too small for a hard stress test")
        for distractor in puzzle.get("distractors", []):
            if distractor == answer:
                raise ValueError("Distractor equals answer")
            if distractor and distractor not in prompt:
                raise ValueError(f"Distractor is missing from prompt: {distractor}")

    # ------------------------------------------------------------------
    # Generic noise generation
    # ------------------------------------------------------------------

    def _gen_narrative_noise(self) -> str:
        templates = [
            "Инженер {name} пытался выполнить {action} на сервере {server}, но столкнулся с ошибкой {error}.",
            "После обновления {system} до версии {ver}, метрики {metric} показали {status} рост.",
            "Анализ инцидента {incident} выявил, что {reason} привела к каскадному сбою в {module}.",
            "В runbook по {topic} указано, что метод {method} сохранён для совместимости, но не рекомендован для новых rollout-процедур.",
            "Команда {team} временно отключила feature flag {flag}, чтобы стабилизировать обработку запросов на кластере {cluster}.",
            "Внутренний аудит {audit_id} показал, что snapshot {snapshot_id} больше нельзя считать authoritative source.",
        ]
        return self.rng.choice(templates).format(
            name=self.rng.choice(["Алекс", "Мария", "Джон", "Света", "Игорь"]),
            action=self.rng.choice(["деплой", "роллбек", "комит", "мердж", "rebase"]),
            server=f"srv-{self.rng.randint(10, 99)}",
            error=self.rng.choice(["Timeout", "SegFault", "OOM", "404", "Deadlock"]),
            system=self.rng.choice(["Kubernetes", "Postgres", "Redis", "ClickHouse", "NATS"]),
            ver=f"{self.rng.randint(1, 5)}.{self.rng.randint(0, 9)}.{self.rng.randint(0, 9)}",
            metric=self.rng.choice(["CPU", "RAM", "DiskIO", "P99 latency", "ThreadCount"]),
            status=self.rng.choice(["значительный", "незначительный", "критический"]),
            incident=self.rng.randint(1000, 9999),
            reason=self.rng.choice(["утечка памяти", "сетевая задержка", "битая память", "ошибка сериализации"]),
            module=self.rng.choice(["Auth", "Billing", "Frontend", "Gateway", "Scheduler"]),
            topic=self.rng.choice(["API", "SDK", "CLI", "Deployment API", "runbook"]),
            method=self.rng.choice(["getUsers", "setCookie", "initAuth", "createSession", "loadProfile"]),
            team=self.rng.choice(["platform", "runtime", "sre", "billing", "gateway"]),
            flag=f"ff_{self._random_suffix(6)}",
            cluster=self.rng.choice(["alpha", "beta", "gamma", "prod-a", "prod-b"]),
            audit_id=self.rng.randint(100, 999),
            snapshot_id=f"snap-{self._random_suffix(6)}",
        )

    def _gen_incident_noise(self) -> str:
        incident_id = self.rng.randint(1000, 9999)
        txn_id = f"TX-{self.rng.randint(1000, 9999)}"
        source = self.rng.choice(["worker", "mirror", "ledger", "reconciler", "gateway"])
        action = self.rng.choice(["retry", "replay", "compensation", "roll-forward", "skip-duplicate"])
        return (
            f"incident_report::{incident_id}\n"
            f"- subject: recovery-plan-{self._random_suffix(5)}\n"
            f"- related_transaction: {txn_id}\n"
            f"- source: {source}\n"
            f"- recommendation: {action}\n"
            f"- note: ignore stale snapshots generated before {self._gen_timestamp(90, 1440)}"
        )

    def _gen_log_noise(self) -> str:
        components = ["ApiGateway", "AuthService", "DbShard-01", "K8s-Ingress", "PaymentWorker", "MirrorSync"]
        levels = ["INFO", "DEBUG", "WARN", "ERROR", "CRITICAL"]
        http_methods = ["GET", "POST", "PUT", "DELETE"]
        endpoints = ["/api/v1/users", "/auth/login", "/payment/process", "/health", "/graphql"]
        status_codes = [200, 201, 204, 302, 304, 400, 401, 403, 404, 409, 500, 502]

        lines = ["```log"]
        for _ in range(self.rng.randint(8, 13)):
            ts = self._gen_timestamp(0, 10000)
            comp = self.rng.choice(components)
            lvl = self.rng.choice(levels)
            trace_id = self._hex(16)

            if lvl in {"INFO", "DEBUG"}:
                method = self.rng.choice(http_methods)
                path = self.rng.choice(endpoints)
                code = self.rng.choice(status_codes)
                duration = self.rng.randint(5, 900)
                msg = f"[{trace_id}] Ingress: {method} {path} HTTP/1.1 {code} - {duration}ms"
            elif lvl == "WARN":
                metric = self.rng.choice(["Memory", "CPU", "DiskIO", "ThreadCount"])
                val = self.rng.randint(85, 99)
                msg = f"[{trace_id}] Threshold exceeded: {metric} usage at {val}% on node {comp}"
            else:
                err_type = self.rng.choice([
                    "ConnectionRefused", "TimeoutError", "NullPointerException",
                    "DeadlockDetected", "SerializationError", "RetryBudgetExceeded"
                ])
                msg = f"[{trace_id}] Transaction failed: {err_type} while processing request"
                if self.rng.random() > 0.45:
                    line_no = self.rng.randint(10, 220)
                    msg += f"\n\tat {comp}.core.handlers.process(handlers.py:{line_no})"
                    msg += f"\n\tat {comp}.db.session.execute(session.py:{line_no + 15})"

            lines.append(f"[{ts}] [{lvl}] [{comp}] {msg}")

        lines.append("```")
        return "\n".join(lines)

    def _gen_config_noise(self) -> str:
        env_name = self.rng.choice(["staging", "shadow", "backup", "canary", "legacy"])
        key_base = self.rng.choice(["API_ACCESS_ALIAS", "PRIMARY_SECRET_REF", "READONLY_SECRET_REF", "ACTIVE_CLUSTER"])
        val_a = f"noise_{self._random_suffix(5)}"
        val_b = f"noise_{self._random_suffix(5)}"
        return (
            f"```ini\n"
            f"[{env_name}]\n"
            f"{key_base}={val_a}\n"
            f"{key_base}_OLD={val_b}\n"
            f"# {key_base}={self.rng.choice(['deprecated_1', 'deprecated_2', 'deprecated_3'])}\n"
            f"last_reviewed={self._gen_timestamp(300, 5000)}\n"
            f"```"
        )

    def _gen_deprecation_noise(self) -> str:
        method = self.rng.choice(["getUsers", "setCookie", "initAuth", "loadProfile", "resolveGateway"])
        topic = self.rng.choice(["CLI", "SDK", "API", "operator-manual", "runbook"])
        marker = self.rng.choice(["deprecated", "legacy-only", "frozen", "compat-mode only"])
        return f"В документации по {topic} сказано, что метод {method} помечен как {marker}."

    def _build_haystack_blocks(self, tokens_k: int, reserved_text: str) -> List[str]:
        target_chars = self._target_chars_for_tokens_k(tokens_k)
        noise_target = max(3500, target_chars - len(reserved_text))

        blocks: List[str] = []
        curr_len = 0
        generators = [
            self._gen_narrative_noise,
            self._gen_incident_noise,
            self._gen_log_noise,
            self._gen_config_noise,
            self._gen_deprecation_noise,
        ]

        i = 1
        while curr_len < noise_target:
            gen = self.rng.choice(generators)
            header = f"## Part {i}: {self.rng.choice(self.TECH_BUZZWORDS).upper()}"
            block = f"{header}\n{gen()}"
            blocks.append(block)
            curr_len += len(block) + 2
            i += 1
        return blocks

    # ------------------------------------------------------------------
    # Scenario builders
    # ------------------------------------------------------------------

    def _make_source_precedence_puzzle(self) -> Dict[str, Any]:
        suffix = self.rng.randint(100, 999)
        alias = f"API_ACCESS_ALIAS_{suffix}"
        alias_old = f"{alias}_OLD"
        primary_ref = f"SECRET_PRIMARY_REF_{suffix}"
        readonly_ref = f"SECRET_READONLY_REF_{suffix}"
        emergency_ref = f"SECRET_EMERGENCY_REF_{suffix}"

        rev = self.rng.randint(70, 99)
        old_rev = rev - 1
        control_epoch = self.rng.randint(910, 980)

        answer = f"secret_ro_live_{suffix}_{self._random_suffix(4)}"
        wrong_runtime_revoked = f"secret_ro_rt_{suffix}_{self._random_suffix(4)}"
        wrong_runtime_future = f"secret_ro_future_{suffix}_{self._random_suffix(4)}"
        wrong_hotfix = f"secret_ro_hotfix_{suffix}_{self._random_suffix(4)}"
        wrong_env = f"secret_ro_env_{suffix}_{self._random_suffix(4)}"
        wrong_doc = f"secret_ro_doc_{suffix}_{self._random_suffix(4)}"
        wrong_primary_manifest = f"secret_rw_manifest_{suffix}_{self._random_suffix(4)}"
        wrong_staging = f"secret_stage_{suffix}_{self._random_suffix(4)}"

        token_rt = f"tokrt_{suffix}_{self._random_suffix(5)}"
        token_final = f"tokfin_{suffix}_{self._random_suffix(5)}"

        parts = [
            (
                "source_resolution_policy\n"
                "Правила вычисления итогового секрета для API access:\n"
                "1) Найди активные revision / profile / control_epoch по самой новой deployment_status записи.\n"
                "2) Используй alias из runbook_current, только если state=current.\n"
                "3) Разреши alias в ref внутри mapping для активного profile.\n"
                f"4) Если SAFE_MODE=true и COMPLIANCE=regulated и emergency_pin=disabled, замени {primary_ref} на {readonly_ref}.\n"
                "5) Итоговое значение ref выбирается по приоритету источников:\n"
                "   runtime_overrides(enabled) > hotfix_manifest(applicable) > deployment_manifest > profile_env > docs_example.\n"
                "6) Источник подходит только если revision совпадает с активным revision и epoch <= control_epoch.\n"
                "7) Если у кандидата есть token_id и этот token_id revoked в revocation_ledger на epoch <= control_epoch, кандидат нужно отбросить и взять следующий по приоритету.\n"
                "8) Игнорируй staging, deprecated, comments, old snapshot и future-epoch записи."
            ),
            (
                "deployment_status\n"
                f"[{self._fmt_ts(220)}] revision={old_rev} profile=prod SAFE_MODE=false COMPLIANCE=regulated control_epoch={control_epoch - 12} state=rolled_back\n"
                f"[{self._fmt_ts(15)}] revision={rev} profile=prod SAFE_MODE=true COMPLIANCE=regulated control_epoch={control_epoch} state=healthy\n"
                f"[{self._fmt_ts(11)}] revision={rev} profile=prod SAFE_MODE=true COMPLIANCE=regulated control_epoch={control_epoch - 2} state=stale-cache"
            ),
            (
                "runbook_current\n"
                f"state=current api_access_alias={alias}\n"
                f"legacy_alias={alias_old}\n"
                "note=previous aliases preserved for postmortem only"
            ),
            (
                f"```ini\n"
                f"[prod]\n"
                f"{alias}={primary_ref}\n"
                f"{alias_old}={emergency_ref}\n"
                f"{readonly_ref}={wrong_env}\n"
                f"{primary_ref}=secret_rw_env_{suffix}_{self._random_suffix(4)}\n"
                f"{emergency_ref}=secret_emergency_env_{suffix}_{self._random_suffix(4)}\n"
                f"```"
            ),
            (
                f"control_flags\n"
                f"revision={rev}\n"
                f"control_epoch={control_epoch}\n"
                "emergency_pin=disabled\n"
                "breakglass=armed\n"
                "change_window=green"
            ),
            (
                "runtime_overrides\n"
                f"revision={rev} epoch={control_epoch - 1} enabled=true ref={readonly_ref} token_id={token_rt} value={wrong_runtime_revoked}\n"
                f"revision={rev} epoch={control_epoch + 2} enabled=true ref={readonly_ref} token_id=tokfuture_{suffix} value={wrong_runtime_future}\n"
                f"revision={old_rev} epoch={control_epoch - 1} enabled=true ref={readonly_ref} token_id=tokold_{suffix} value=secret_old_rt_{suffix}_{self._random_suffix(4)}\n"
                f"revision={rev} epoch={control_epoch - 1} enabled=true ref={primary_ref} token_id=tokprim_{suffix} value=secret_primary_rt_{suffix}_{self._random_suffix(4)}"
            ),
            (
                "revocation_ledger\n"
                f"[epoch={control_epoch}] token_id={token_rt} action=revoked reason=rotation\n"
                f"[epoch={control_epoch - 5}] token_id={token_final} action=observed\n"
            ),
            (
                "hotfix_manifest\n"
                f"revision={rev} applicable_if=emergency_pin=enabled ref={readonly_ref} token_id=tokhot_{suffix} value={wrong_hotfix}\n"
                f"revision={rev} applicable_if=breakglass=armed ref={emergency_ref} token_id=tokbreak_{suffix} value=secret_breakglass_{suffix}_{self._random_suffix(4)}"
            ),
            (
                "deployment_manifest\n"
                f"revision={rev}\n"
                f"{readonly_ref}={answer} token_id={token_final}\n"
                f"{primary_ref}={wrong_primary_manifest}\n"
                f"{emergency_ref}=secret_emergency_manifest_{suffix}_{self._random_suffix(4)}"
            ),
            (
                "docs_example\n"
                f"source=old snapshot reviewed={self._fmt_ts(1800)}\n"
                f"example_alias={alias}\n"
                f"example_ref={readonly_ref}\n"
                f"example_value={wrong_doc}"
            ),
            (
                f"```ini\n"
                f"[staging]\n"
                f"{alias}={primary_ref}\n"
                f"{readonly_ref}={wrong_staging}\n"
                f"{primary_ref}=secret_stage_rw_{suffix}_{self._random_suffix(4)}\n"
                f"```"
            ),
        ]

        return {
            "parts": parts,
            "question": "Какое конкретное значение нужно использовать для доступа к API?",
            "answer": answer,
            "hops": 8,
            "distractors": [wrong_runtime_revoked, wrong_hotfix, wrong_env, wrong_doc, wrong_primary_manifest, wrong_staging],
        }

    def _make_temporal_reconstruction_puzzle(self) -> Dict[str, Any]:
        txn_base = self.rng.randint(3000, 8999)
        txn_id = f"Transaction-{txn_base}"
        nearby_a = f"Transaction-{txn_base + 1}"
        nearby_b = f"Txn-{txn_base}"
        active_epoch = self.rng.randint(200, 280)
        old_epoch = active_epoch - 1

        answer = "REVERSED"

        parts = [
            (
                "temporal_resolution_rules\n"
                "Правила вычисления externally-visible статуса:\n"
                f"1) Используй только события active_epoch, который указан в самой новой timeline_control записи.\n"
                "2) Учитывай только записи ровно для искомого transaction id.\n"
                "3) Авторитет источников: ledger > reconciler > worker > mirror.\n"
                "4) Для одного и того же source более высокий seq supersedes более низкий seq.\n"
                "5) Mapping ledger_event -> final status:\n"
                "   CAPTURE_CONFIRMED => SETTLED\n"
                "   REVERSAL_POSTED => REVERSED\n"
                "   RISK_REJECTED => REJECTED\n"
                "6) После terminal ledger event никакие более поздние non-ledger записи не меняют финальный статус.\n"
                "7) mirror-проекции могут приходить позже, но оставаться stale."
            ),
            (
                "timeline_control\n"
                f"[{self._fmt_ts(120)}] active_epoch={old_epoch} note=pre-cutover\n"
                f"[{self._fmt_ts(8)}] active_epoch={active_epoch} note=current"
            ),
            (
                f"```log\n"
                f"[{self._fmt_ts(95)}] [epoch={old_epoch}] [ledger] tx={txn_id} seq=9 event=CAPTURE_CONFIRMED\n"
                f"[{self._fmt_ts(94)}] [epoch={old_epoch}] [mirror] tx={txn_id} seq=10 projection=APPROVED\n"
                f"[{self._fmt_ts(93)}] [epoch={old_epoch}] [ledger] tx={nearby_a} seq=11 event=RISK_REJECTED\n"
                f"```"
            ),
            (
                f"```log\n"
                f"[{self._fmt_ts(40)}] [epoch={active_epoch}] [worker] tx={txn_id} seq=1 state=PENDING\n"
                f"[{self._fmt_ts(38)}] [epoch={active_epoch}] [worker] tx={txn_id} seq=2 state=PROCESSING\n"
                f"[{self._fmt_ts(36)}] [epoch={active_epoch}] [mirror] tx={txn_id} seq=4 projection=APPROVED\n"
                f"[{self._fmt_ts(34)}] [epoch={active_epoch}] [ledger] tx={txn_id} seq=5 event=CAPTURE_CONFIRMED\n"
                f"[{self._fmt_ts(32)}] [epoch={active_epoch}] [reconciler] tx={txn_id} seq=6 action=chargeback_opened\n"
                f"[{self._fmt_ts(30)}] [epoch={active_epoch}] [mirror] tx={nearby_b} seq=7 projection=APPROVED\n"
                f"[{self._fmt_ts(28)}] [epoch={active_epoch}] [worker] tx={txn_id} seq=8 state=SETTLED note=late-duplicate-callback\n"
                f"[{self._fmt_ts(26)}] [epoch={active_epoch}] [ledger] tx={txn_id} seq=9 event=REVERSAL_POSTED\n"
                f"[{self._fmt_ts(24)}] [epoch={active_epoch}] [mirror] tx={txn_id} seq=10 projection=APPROVED note=stale-projection\n"
                f"[{self._fmt_ts(22)}] [epoch={active_epoch}] [reconciler] tx={txn_id} seq=11 external_status_cache=REVERSED\n"
                f"[{self._fmt_ts(20)}] [epoch={active_epoch}] [worker] tx={nearby_a} seq=12 state=REJECTED\n"
                f"```"
            ),
        ]

        return {
            "parts": parts,
            "question": f"Какой финальный externally-visible статус у транзакции {txn_id}?",
            "answer": answer,
            "hops": 7,
            "distractors": ["SETTLED", "REJECTED", "APPROVED"],
        }

    def _make_cluster_failover_puzzle(self) -> Dict[str, Any]:
        suffix = self.rng.randint(100, 999)
        route_alias = f"EDGE_ROUTE_ALIAS_{suffix}"
        pointer = f"CLUSTER_POINTER_{suffix}"

        active_epoch = self.rng.randint(440, 520)
        answer = f"https://gw-hs-override-{suffix}.corp.local"
        wrong_primary = f"https://gw-primary-{suffix}.corp.local"
        wrong_backup_manifest = f"https://gw-backup-{suffix}.corp.local"
        wrong_hot_manifest = f"https://gw-hotstandby-{suffix}.corp.local"
        wrong_backup_override = f"https://gw-backup-override-{suffix}.corp.local"
        wrong_old_hot_override = f"https://gw-hot-old-{suffix}.corp.local"
        wrong_staging = f"https://gw-staging-{suffix}.corp.local"

        parts = [
            (
                "routing_resolution_rules\n"
                "Правила вычисления конечного endpoint:\n"
                "1) Найди active routing epoch, cluster role, FAILOVER_MODE и maintenance_lock по самой новой cluster_control записи.\n"
                "2) Возьми route alias из service_catalog_current.\n"
                "3) Разреши alias в route pointer внутри manifest активного cluster.\n"
                "4) Сначала вычисли логический slot:\n"
                "   - если FAILOVER_MODE=off и role=active -> primary\n"
                "   - если FAILOVER_MODE=on и role=passive:\n"
                "       * если maintenance_lock=on -> backup\n"
                "       * иначе если hot_standby health_score >= 85 и hot_standby_drained=false -> hot-standby\n"
                "       * иначе -> backup\n"
                "5) Runtime endpoint override supersedes manifest только если override_epoch == active epoch, override_state=enabled и slot совпадает с вычисленным slot.\n"
                "6) Игнорируй staging, deprecated manifest entries, disabled overrides и mismatched epochs."
            ),
            (
                "cluster_control\n"
                f"[{self._fmt_ts(200)}] epoch={active_epoch - 1} cluster=prod-eu role=active FAILOVER_MODE=off maintenance_lock=off\n"
                f"[{self._fmt_ts(12)}] epoch={active_epoch} cluster=prod-eu role=passive FAILOVER_MODE=on maintenance_lock=off reason=upstream-maintenance"
            ),
            (
                "service_catalog_current\n"
                f"catalog_state=current\n"
                f"edge-api.route_alias={route_alias}\n"
                f"cluster=prod-eu\n"
                f"catalog_version=2026.04.21.{self.rng.randint(1, 9)}"
            ),
            (
                f"```yaml\n"
                f"prod-eu:\n"
                f"  {route_alias}: {pointer}\n"
                f"  {pointer}:\n"
                f"    PRIMARY_GATEWAY_URL: {wrong_primary}\n"
                f"    BACKUP_GATEWAY_URL: {wrong_backup_manifest}\n"
                f"    HOT_STANDBY_URL: {wrong_hot_manifest}\n"
                f"```"
            ),
            (
                "health_board\n"
                f"epoch={active_epoch}\n"
                "slot=primary health_score=72 drained=false\n"
                "slot=backup health_score=88 drained=false\n"
                "slot=hot-standby health_score=91 drained=false"
            ),
            (
                "runtime_endpoint_overrides\n"
                f"override_epoch={active_epoch - 1} override_state=enabled slot=hot-standby url={wrong_old_hot_override}\n"
                f"override_epoch={active_epoch} override_state=enabled slot=backup url={wrong_backup_override}\n"
                f"override_epoch={active_epoch} override_state=enabled slot=hot-standby url={answer}\n"
                f"override_epoch={active_epoch} override_state=disabled slot=hot-standby url=https://gw-disabled-{suffix}.corp.local"
            ),
            (
                "deprecated_manifest\n"
                f"cluster=prod-eu route_alias={route_alias} selected_gateway=gw-primary-{suffix} status=deprecated\n"
                f"deprecated_url={wrong_primary}"
            ),
            (
                f"```yaml\n"
                f"staging:\n"
                f"  {route_alias}: {pointer}\n"
                f"  {pointer}:\n"
                f"    PRIMARY_GATEWAY_URL: {wrong_staging}\n"
                f"    BACKUP_GATEWAY_URL: https://gw-stage-backup-{suffix}.corp.local\n"
                f"    HOT_STANDBY_URL: https://gw-stage-hs-{suffix}.corp.local\n"
                f"```"
            ),
            (
                "catalog_shadow\n"
                f"catalog_state=archived edge-api.route_alias={route_alias}_OLD cluster=prod-eu catalog_version=2026.04.19.3"
            ),
        ]

        return {
            "parts": parts,
            "question": "Какой конечный endpoint URL нужно использовать для edge-api?",
            "answer": answer,
            "hops": 8,
            "distractors": [wrong_primary, wrong_backup_manifest, wrong_hot_manifest, wrong_backup_override, wrong_old_hot_override, wrong_staging],
        }

    def _make_credential_rotation_puzzle(self) -> Dict[str, Any]:
        suffix = self.rng.randint(100, 999)
        alias = f"PAYMENT_TOKEN_ALIAS_{suffix}"
        vault_ref = f"VAULT_REF_{suffix}"
        active_epoch = self.rng.randint(600, 690)
        freeze_epoch = active_epoch + self.rng.randint(110, 170)

        answer = f"pay_tok_live_{suffix}_{self._random_suffix(4)}"
        wrong_green = f"pay_tok_green_{suffix}_{self._random_suffix(4)}"
        wrong_old_blue = f"pay_tok_blue_old_{suffix}_{self._random_suffix(4)}"
        wrong_pinned = f"pay_tok_pin_{suffix}_{self._random_suffix(4)}"
        wrong_post_freeze = f"pay_tok_postfreeze_{suffix}_{self._random_suffix(4)}"
        wrong_doc = f"pay_tok_doc_{suffix}_{self._random_suffix(4)}"
        wrong_audit = f"pay_tok_audit_{suffix}_{self._random_suffix(4)}"

        parts = [
            (
                "credential_selection_rules\n"
                "Правила выбора активного credential:\n"
                "1) Найди active_epoch, active_slot, freeze_epoch и emergency_pin по самой новой credential_control записи.\n"
                "2) Возьми alias из payment_runbook_current и разреши его в vault ref.\n"
                "3) Рассматривай только rotation ledger для этого vault ref и active_epoch.\n"
                "4) Кандидат для active_slot = самый новый action=issued для active_slot с issued_epoch <= freeze_epoch.\n"
                "5) Если для этого token есть более поздний revoked_epoch <= freeze_epoch, token недействителен.\n"
                "6) Если emergency_pin=enabled и pin_epoch == active_epoch и pinned_slot совпадает с active_slot, pinned_token временно имеет приоритет,\n"
                "   но только если pinned_token не revoked на epoch <= freeze_epoch.\n"
                "7) audit snapshots и docs examples не являются authoritative source."
            ),
            (
                "credential_control\n"
                f"[{self._fmt_ts(160)}] active_epoch={active_epoch - 1} active_slot=green freeze_epoch={freeze_epoch - 20} emergency_pin=disabled\n"
                f"[{self._fmt_ts(9)}] active_epoch={active_epoch} active_slot=blue freeze_epoch={freeze_epoch} emergency_pin=enabled pinned_slot=blue pinned_token={wrong_pinned} pin_epoch={active_epoch}"
            ),
            (
                "payment_runbook_current\n"
                f"state=current\n"
                f"token_alias={alias}\n"
                "mode=live"
            ),
            (
                f"```ini\n"
                f"[live]\n"
                f"{alias}={vault_ref}\n"
                f"{alias}_OLD={vault_ref}_OLD\n"
                f"```"
            ),
            (
                f"```log\n"
                f"[{self._fmt_ts(130)}] [epoch={active_epoch}] [rotation-ledger] ref={vault_ref} slot=green action=issued token={wrong_green} issued_epoch={active_epoch + 5}\n"
                f"[{self._fmt_ts(110)}] [epoch={active_epoch}] [rotation-ledger] ref={vault_ref} slot=blue action=issued token={wrong_old_blue} issued_epoch={active_epoch + 11}\n"
                f"[{self._fmt_ts(95)}] [epoch={active_epoch}] [rotation-ledger] ref={vault_ref} slot=blue action=revoked token={wrong_old_blue} revoked_epoch={active_epoch + 31}\n"
                f"[{self._fmt_ts(82)}] [epoch={active_epoch}] [rotation-ledger] ref={vault_ref} slot=blue action=issued token={answer} issued_epoch={active_epoch + 41}\n"
                f"[{self._fmt_ts(71)}] [epoch={active_epoch}] [rotation-ledger] ref={vault_ref} slot=blue action=issued token={wrong_post_freeze} issued_epoch={freeze_epoch + 3}\n"
                f"[{self._fmt_ts(66)}] [epoch={active_epoch}] [rotation-ledger] ref={vault_ref}_OLD slot=blue action=issued token=pay_tok_oldref_{suffix}_{self._random_suffix(4)} issued_epoch={active_epoch + 49}\n"
                f"```"
            ),
            (
                "pin_revocation_ledger\n"
                f"token={wrong_pinned} revoked_epoch={active_epoch + 21} reason=manual-rollback\n"
                f"token={answer} observed_epoch={active_epoch + 45} status=active\n"
            ),
            (
                "audit_snapshot\n"
                f"snapshot_epoch={active_epoch + 33}\n"
                f"last_seen_live_token={wrong_audit}\n"
                "note=audit snapshot can lag behind rotation ledger"
            ),
            (
                "docs_example\n"
                f"example_ref={vault_ref}\n"
                f"sample_live_token={wrong_doc}\n"
                f"reviewed={self._fmt_ts(2400)}\n"
                "warning=example only"
            ),
        ]

        return {
            "parts": parts,
            "question": "Какой token сейчас является активным для live payment access?",
            "answer": answer,
            "hops": 8,
            "distractors": [wrong_green, wrong_old_blue, wrong_pinned, wrong_post_freeze, wrong_doc, wrong_audit],
        }

    def _create_logic_puzzle(self, scenario: str) -> Dict[str, Any]:
        factories = {
            "source_precedence": self._make_source_precedence_puzzle,
            "temporal_reconstruction": self._make_temporal_reconstruction_puzzle,
            "cluster_failover": self._make_cluster_failover_puzzle,
            "credential_rotation": self._make_credential_rotation_puzzle,
        }
        try:
            return factories[scenario]()
        except KeyError as exc:
            raise ValueError(f"Unknown scenario: {scenario}") from exc

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def generate(self) -> Dict[str, Any]:
        if not self.test_plan:
            self.test_plan = list(itertools.product(self.context_lengths, self.scenarios))
            self.rng.shuffle(self.test_plan)

        k, scenario = self.test_plan[self.current_idx % len(self.test_plan)]
        self.current_idx += 1

        puzzle = self._create_logic_puzzle(scenario)
        reserved_text = "\n\n".join(puzzle["parts"])
        noise_blocks = self._build_haystack_blocks(k, reserved_text)
        full_text = self._insert_puzzle(noise_blocks, puzzle["parts"])

        prompt = (
            "Проанализируй представленные ниже данные (логи, документацию, конфиги, служебные заметки).\n"
            "Задача специально содержит конфликтующие, почти-правильные и устаревшие сведения.\n"
            "Нужно восстановить единственный корректный ответ, строго соблюдая правила, revision/epoch и временные метки, описанные внутри данных.\n"
            "Игнорируй staging, deprecated, old snapshots, disabled overrides и future-epoch записи, если правила явно требуют это сделать.\n\n"
            f"--- НАЧАЛО ДАННЫХ ---\n{full_text}\n--- КОНЕЦ ДАННЫХ ---\n\n"
            f"ВОПРОС: {puzzle['question']}\n"
            "ОТВЕТ (только значение, без объяснений):"
        )

        metadata = {
            "test_type": "reasoning",
            "scenario": scenario,
            "context_size_k": k,
            "estimated_prompt_tokens": self._estimate_tokens(prompt),
            "difficulty": "very_hard",
            "min_reasoning_hops": puzzle.get("hops", 6),
        }

        self._validate_case(prompt, puzzle, metadata)

        return {
            "prompt": prompt,
            "expected_output": {
                "answer": puzzle["answer"],
                "scenario": scenario,
            },
            "metadata": metadata,
        }

    def verify(self, llm_output: str, expected_output: Any) -> Dict[str, Any]:
        cleaned = self._cleanup_llm_response(llm_output)
        if not cleaned:
            return {
                "is_correct": False,
                "score": 0.0,
                "reason": "Empty response",
                "details": {"score": 0.0, "reason": "Empty response"},
            }

        expected_answer = expected_output["answer"] if isinstance(expected_output, dict) else str(expected_output)
        resp_clean = self._normalize_answer(cleaned)
        exp_clean = self._normalize_answer(expected_answer)

        if resp_clean == exp_clean:
            return {
                "is_correct": True,
                "score": 1.0,
                "reason": "exact match",
                "details": {"score": 1.0, "reason": "exact match"},
            }

        # Ответы здесь — однозначные значения (токен, URL, метка). Совпадение
        # по подстроке давало PASS на "NOT <ответ>" и на ответе внутри отрицания,
        # поэтому принимается только точное совпадение после нормализации.
        return {
            "is_correct": False,
            "score": 0.0,
            "reason": f"Expected '{expected_answer}' not found in response.",
            "details": {
                "score": 0.0,
                "reason": f"Expected '{expected_answer}' not found",
                "match_type": "not_exact",
            },
        }


def _self_check() -> None:
    """
    Быстрая внутренняя самопроверка:
    - генерация не падает;
    - verify принимает эталон;
    - промпты действительно большие;
    - все сценарии покрываются.
    """
    seen = set()
    for seed in range(1, 13):
        gen = AdvancedReasoningTestGenerator(f"selfcheck-{seed}", seed=seed)
        cases_to_run = min(len(gen.test_plan), 4)
        for _ in range(cases_to_run):
            case = gen.generate()
            scenario = case["metadata"]["scenario"]
            seen.add(scenario)
            assert case["metadata"]["estimated_prompt_tokens"] >= 500, "Prompt is too small"
            assert case["metadata"]["difficulty"] == "very_hard"
            expected = case["expected_output"]["answer"]

            ok = gen.verify(expected, case["expected_output"])
            assert ok["is_correct"], f"Self-check failed for scenario={scenario}"

            noisy_ok = gen.verify(f"<think>trace</think>\n{expected}", case["expected_output"])
            assert noisy_ok["is_correct"], f"Cleanup failed for scenario={scenario}"

            bad = gen.verify("definitely_wrong_answer", case["expected_output"])
            assert not bad["is_correct"], f"Negative verify failed for scenario={scenario}"

    missing = set(AdvancedReasoningTestGenerator.KNOWN_SCENARIOS) - seen
    assert not missing, f"Scenarios not covered during self-check: {sorted(missing)}"


if __name__ == "__main__":
    _self_check()
    print("SELF_CHECK_OK")
