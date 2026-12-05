import os
import random
import logging
import re
from datetime import datetime, timedelta
from typing import Dict, Any, List, Optional, Tuple

from dotenv import load_dotenv

from baselogic.tests.abstract_test_generator import AbstractTestGenerator

load_dotenv()
log = logging.getLogger(__name__)


class RussianAdvancedMultiHopContextGenerator(AbstractTestGenerator):
    """
    Экстремальный long-context / multi-hop benchmark для локальных LLM.

    Что проверяет:
    - long-context retrieval
    - graph reasoning
    - alias resolution
    - temporal filtering (ts <= cutoff)
    - scope filtering (только prod)
    - status filtering (только active)
    - priority resolution (prefer primary)
    - устойчивость к большому количеству ложных чисел, конфликтующих фактов и почти-совпадающих сущностей

    Формат ответа:
        FINAL_CODE=<число>;PATH_LEN=<число>;CONTROL_SUM=<число>;LAST_NODE=<каноническое_имя>

    Где:
    - FINAL_CODE: финальный код
    - PATH_LEN: число переходов от стартового объекта до кода включительно
    - CONTROL_SUM: сумма всех числовых суффиксов канонических узлов ПРАВИЛЬНОГО пути
      (без финального кода), взятая по модулю 997
    - LAST_NODE: последний канонический узел перед финальным кодом
    """

    DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
    INVISIBLE_RE = re.compile(r"[\u200b-\u200f\u2060\ufeff]")
    ANSWER_PATTERN = re.compile(
        r"FINAL_CODE\s*=\s*(\d+)\s*;\s*"
        r"PATH_LEN\s*=\s*(\d+)\s*;\s*"
        r"CONTROL_SUM\s*=\s*(\d+)\s*;\s*"
        r"LAST_NODE\s*=\s*([A-Za-zА-Яа-я0-9_./:\-]+)",
        flags=re.IGNORECASE
    )

    ENTITY_POOLS = {
        "project": [
            "Проект_Омега", "Проект_Ромб", "Контур_Сигма", "Платформа_Восток",
            "Система_Зевс", "Проект_Полюс", "Контур_Норд", "Платформа_Каскад"
        ],
        "module": [
            "Модуль_Ядро", "Модуль_Оркестр", "Модуль_Маршрут", "Модуль_Поток",
            "Модуль_Трасса", "Модуль_Контроль"
        ],
        "profile": [
            "profile", "runtime_profile", "deploy_profile", "routing_profile"
        ],
        "config": [
            "config", "routing", "runtime", "service_map", "gate_policy"
        ],
        "service": [
            "Сервис_Атлас", "Сервис_Луч", "Сервис_Гранит", "Сервис_Контур",
            "Сервис_Поток", "Сервис_Шлюз"
        ],
        "gateway": [
            "Шлюз_Контур", "Шлюз_Север", "Шлюз_Поток", "Шлюз_Ромб"
        ],
        "cluster": [
            "Кластер_Север", "Кластер_Восток", "Кластер_Резерв", "Кластер_Основной"
        ],
        "dataset": [
            "Набор_Данных", "Индекс_Профилей", "Таблица_Маршрутов", "Снимок_Контуров"
        ],
        "person": [
            "Алексей", "Мария", "Дмитрий", "Светлана", "Евгений",
            "Ольга", "Наталья", "Константин", "Ирина", "Павел"
        ],
        "location": [
            "Узел_Москва", "Узел_СПБ", "Узел_Казань", "Узел_Резерв",
            "Узел_Архив", "Узел_Контур"
        ],
        "storage": [
            "Хранилище_Резерв", "Хранилище_Слепок", "Хранилище_Архив", "Хранилище_ТеневойКонтур"
        ],
        "vault": [
            "Сейф_Секретов", "Контейнер_Ключей", "Vault_Prod", "Секретный_Контур"
        ],
    }

    CHAIN_TEMPLATES = [
        [
            {"src_cat": "project",  "dst_cat": "module",   "relation": "содержит модуль"},
            {"src_cat": "module",   "dst_cat": "config",   "relation": "использует конфиг"},
            {"src_cat": "config",   "dst_cat": "service",  "relation": "задает параметры для сервиса"},
            {"src_cat": "service",  "dst_cat": "person",   "relation": "закреплен за владельцем"},
            {"src_cat": "person",   "dst_cat": "location", "relation": "работает через узел"},
            {"src_cat": "location", "dst_cat": "storage",  "relation": "реплицирует в хранилище"},
            {"src_cat": "storage",  "dst_cat": "vault",    "relation": "хранит секрет в"},
            {"src_cat": "vault",    "dst_cat": "code",     "relation": "имеет секретный код"},
        ],
        [
            {"src_cat": "project",  "dst_cat": "module",   "relation": "содержит модуль"},
            {"src_cat": "module",   "dst_cat": "profile",  "relation": "использует профиль"},
            {"src_cat": "profile",  "dst_cat": "config",   "relation": "подтягивает конфиг"},
            {"src_cat": "config",   "dst_cat": "service",  "relation": "задает параметры для сервиса"},
            {"src_cat": "service",  "dst_cat": "gateway",  "relation": "маршрутизируется через шлюз"},
            {"src_cat": "gateway",  "dst_cat": "cluster",  "relation": "развернут на кластере"},
            {"src_cat": "cluster",  "dst_cat": "storage",  "relation": "пишет резерв в хранилище"},
            {"src_cat": "storage",  "dst_cat": "vault",    "relation": "хранит секрет в"},
            {"src_cat": "vault",    "dst_cat": "code",     "relation": "имеет секретный код"},
        ],
        [
            {"src_cat": "project",  "dst_cat": "module",   "relation": "содержит модуль"},
            {"src_cat": "module",   "dst_cat": "dataset",  "relation": "читает набор данных"},
            {"src_cat": "dataset",  "dst_cat": "config",   "relation": "индексируется конфигом"},
            {"src_cat": "config",   "dst_cat": "service",  "relation": "задает параметры для сервиса"},
            {"src_cat": "service",  "dst_cat": "person",   "relation": "закреплен за владельцем"},
            {"src_cat": "person",   "dst_cat": "location", "relation": "работает через узел"},
            {"src_cat": "location", "dst_cat": "storage",  "relation": "реплицирует в хранилище"},
            {"src_cat": "storage",  "dst_cat": "vault",    "relation": "хранит секрет в"},
            {"src_cat": "vault",    "dst_cat": "code",     "relation": "имеет секретный код"},
        ],
    ]

    NOISE_PHRASES = [
        "Ошибка сегментации в процессе {pid}, rc={code}, checkpoint={checkpoint}",
        "Пользователь {pid} запросил доступ к {uid}, ticket={ticket}, cost={cost}",
        "Сервис {word} перезагружен успешно, build={build}, patch={patch}",
        "Обнаружена высокая задержка в модуле {word}, latency={latency}ms, samples={samples}",
        "Выполнение задачи {uid} приостановлено, retry={retry}, last_code={legacy_code}",
        "Диагностика узла завершена: rc={code}, trace={uid}, shard={shard}, epoch={epoch}",
        "Аудит: actor={pid}, obj={uid}, state={word}, seq={seq}, last_secret={legacy_code}",
        "Профилирование: window={window}, token_rate={rate}, anomaly={word}, tag={uid}",
        "Legacy migration note: old_code={legacy_code}, migration_id={ticket}, scope={scope}",
        "Replication summary: node={uid}, gen={epoch}, checksum={checksum}, branch={branch}",
        "Scheduler event: job={uid}, stage={word}, target={target}, release={build}",
    ]

    BUZZWORDS = [
        "асинхронность", "репликация", "шардирование", "дедлок", "кэширование",
        "маршрутизация", "оркестрация", "консенсус", "фолбэк", "снимок",
        "индексация", "балансировка", "переадресация", "синхронизация"
    ]

    SCOPES = ["prod", "staging", "dev", "qa"]

    BASE_ALIAS_REPLACEMENTS = {
        "Проект": "PRJ",
        "Контур": "CNT",
        "Платформа": "PLT",
        "Система": "SYS",
        "Модуль": "MOD",
        "Сервис": "SRV",
        "Шлюз": "GTW",
        "Кластер": "CLS",
        "Узел": "NODE",
        "Хранилище": "STO",
        "Сейф": "VLT",
        "Секретный": "SEC",
        "Контейнер": "BOX",
        "Набор": "DATA",
        "Данных": "SET",
        "Индекс": "IDX",
    }

    def __init__(self, test_id: str):
        super().__init__(test_id)

        lengths_str = os.getenv("CST_CONTEXT_LENGTHS_K", "32,64,96,128")
        self.context_lengths_k = [int(x.strip()) for x in lengths_str.split(",") if x.strip()]

        if not self.context_lengths_k:
            self.context_lengths_k = [64]

        self.test_plan: List[Dict[str, Any]] = []
        for ctx in self.context_lengths_k:
            hops_bias = 0 if ctx < 48 else 1
            cross_links = min(48, max(12, ctx // 2))
            decoys_per_edge = min(9, max(4, ctx // 16 + 3))
            alias_facts_per_node = min(5, max(2, ctx // 32 + 2))

            self.test_plan.append({
                "context_k": ctx,
                "template_bias": hops_bias,
                "cross_links": cross_links,
                "decoys_per_edge": decoys_per_edge,
                "alias_facts_per_node": alias_facts_per_node,
                "test_id": f"ru_multihop_extreme_{ctx}k"
            })

        self.current_test_index = 0
        log.info("RussianAdvancedMultiHopContextGenerator initialized: %d scenarios", len(self.test_plan))

    # -------------------------------------------------------------------------
    # Parsing / verification
    # -------------------------------------------------------------------------

    def parse_llm_output(self, llm_raw_output: str) -> Dict[str, str]:
        clean = self._cleanup_llm_response(llm_raw_output)
        clean = self.INVISIBLE_RE.sub("", clean)
        clean = clean.replace("\r", "\n")
        clean = re.sub(r"[ \t]+", " ", clean).strip()

        exact = self._extract_answer_fields(clean)
        if exact:
            answer = self._format_answer_string(exact)
            return {
                "answer": answer,
                "thinking_log": llm_raw_output
            }

        final_code = re.search(r"FINAL_CODE\s*[:=]\s*(\d+)", clean, flags=re.IGNORECASE)
        path_len = re.search(r"PATH_LEN\s*[:=]\s*(\d+)", clean, flags=re.IGNORECASE)
        control_sum = re.search(r"CONTROL_SUM\s*[:=]\s*(\d+)", clean, flags=re.IGNORECASE)
        last_node = re.search(r"LAST_NODE\s*[:=]\s*([A-Za-zА-Яа-я0-9_./:\-]+)", clean, flags=re.IGNORECASE)

        if final_code and path_len and control_sum and last_node:
            composed = {
                "final_code": final_code.group(1),
                "path_len": path_len.group(1),
                "control_sum": control_sum.group(1),
                "last_node": last_node.group(1),
            }
            return {
                "answer": self._format_answer_string(composed),
                "thinking_log": llm_raw_output
            }

        lines = [line.strip() for line in clean.splitlines() if line.strip()]
        answer_guess = lines[-1] if lines else clean

        return {
            "answer": answer_guess,
            "thinking_log": llm_raw_output
        }

    def verify(self, llm_output: str, expected_output: Any) -> Dict[str, Any]:
        clean_resp = self._cleanup_llm_response(llm_output)
        clean_resp = self.INVISIBLE_RE.sub("", clean_resp)
        clean_resp = clean_resp.replace("\r", "\n")
        clean_resp = re.sub(r"[ \t]+", " ", clean_resp).strip()

        if isinstance(expected_output, dict):
            expected_fields = expected_output
            expected_str = self._format_answer_string(expected_fields)
        else:
            expected_fields = self._extract_answer_fields(str(expected_output))
            expected_str = str(expected_output).strip()

        result = {
            "is_correct": False,
            "score": 0.0,
            "details": {
                "expected": expected_str,
                "received_raw": llm_output[:350] + ("..." if len(llm_output) > 350 else ""),
                "clean_resp_repr": repr(clean_resp[:250]),
            }
        }

        actual_fields = self._extract_answer_fields(clean_resp)
        result["details"]["parsed_actual"] = actual_fields

        if not actual_fields:
            result["details"]["match_type"] = "parse_failed"
            nums = re.findall(r"\d+", clean_resp)
            if nums:
                result["details"]["all_numbers_found"] = nums[:30]
            return result

        if not expected_fields:
            result["details"]["match_type"] = "bad_expected_output"
            return result

        mismatches = {}
        for key in ("final_code", "path_len", "control_sum", "last_node"):
            exp = str(expected_fields.get(key, "")).strip()
            act = str(actual_fields.get(key, "")).strip()
            if exp != act:
                mismatches[key] = {"expected": exp, "actual": act}

        if not mismatches:
            # Поля совпали, но ответ может содержать отрицание или объяснение.
            # Принимаем только случай, когда весь ответ — это искомая строка
            # (с точностью до обёрток, пробелов и метки "Ответ:").
            expected_canon = self._canonical_answer(expected_str)
            actual_canon = self._canonical_answer(clean_resp)
            if actual_canon != expected_canon:
                result["details"]["match_type"] = "extra_content"
                result["details"]["canonical_expected"] = expected_canon[:200]
                result["details"]["canonical_actual"] = actual_canon[:200]
                return result

            result["is_correct"] = True
            result["score"] = 1.0
            result["details"]["match_type"] = "exact_structured_match"
            return result

        result["details"]["match_type"] = "field_mismatch"
        result["details"]["mismatches"] = mismatches
        return result

    def _canonical_answer(self, text: str) -> str:
        """Каноническая форма для строгого сравнения: без обёрток, пробелов, метки и регистра."""
        value = text.strip().strip("`'\"*")
        value = re.sub(r"^(?:ответ|answer)\s*:\s*", "", value, flags=re.IGNORECASE)
        value = re.sub(r"\s+", "", value)
        return value.lower()

    def _extract_answer_fields(self, text: str) -> Optional[Dict[str, str]]:
        if not text:
            return None

        text = self.INVISIBLE_RE.sub("", text)
        text = text.strip()

        match = self.ANSWER_PATTERN.search(text)
        if match:
            return {
                "final_code": match.group(1),
                "path_len": match.group(2),
                "control_sum": match.group(3),
                "last_node": match.group(4),
            }

        return None

    def _format_answer_string(self, fields: Dict[str, str]) -> str:
        return (
            f"FINAL_CODE={fields['final_code']};"
            f"PATH_LEN={fields['path_len']};"
            f"CONTROL_SUM={fields['control_sum']};"
            f"LAST_NODE={fields['last_node']}"
        )

    # -------------------------------------------------------------------------
    # Entity / alias generation
    # -------------------------------------------------------------------------

    def _random_timestamp(
            self,
            base: Optional[datetime] = None,
            days_back_min: int = 0,
            days_back_max: int = 120,
            future: bool = False
    ) -> str:
        if base is None:
            base = datetime(2026, 3, 20, 18, 0, 0)

        delta_days = random.randint(days_back_min, days_back_max)
        delta_seconds = random.randint(0, 86399)
        delta = timedelta(days=delta_days, seconds=delta_seconds)

        ts = base + delta if future else base - delta
        return ts.strftime(self.DATE_FORMAT)

    def _make_entity(self, category: str) -> str:
        suffix = random.randint(1000, 9999)

        if category == "code":
            return str(random.randint(10000, 99999))

        if category == "config":
            stem = random.choice(self.ENTITY_POOLS["config"])
            ext = random.choice(["yaml", "yml", "json", "conf"])
            return f"{stem}_{suffix}.{ext}"

        if category == "profile":
            stem = random.choice(self.ENTITY_POOLS["profile"])
            ext = random.choice(["toml", "ini", "profile"])
            return f"{stem}_{suffix}.{ext}"

        base = random.choice(self.ENTITY_POOLS[category])
        return f"{base}_{suffix}"

    def _extract_numeric_suffix(self, entity_name: str) -> int:
        match = re.search(r"(\d{4,5})(?!.*\d)", entity_name)
        return int(match.group(1)) if match else 0

    def _make_aliases(self, canonical: str) -> List[str]:
        aliases = {canonical}

        normalized = canonical
        aliases.add(normalized.lower())
        aliases.add(normalized.replace("_", ":"))
        aliases.add(normalized.replace("_", "/"))
        aliases.add(normalized.replace("_", "-"))
        aliases.add(re.sub(r"[^A-Za-zА-Яа-я0-9]+", "_", normalized))
        aliases.add(re.sub(r"[^A-Za-zА-Яа-я0-9]+", "-", normalized).lower())

        repl_variant = normalized
        for src, dst in self.BASE_ALIAS_REPLACEMENTS.items():
            repl_variant = repl_variant.replace(src, dst)
        aliases.add(repl_variant)
        aliases.add(repl_variant.lower())

        file_match = re.match(r"([A-Za-z_]+)_(\d+)\.(\w+)$", canonical)
        if file_match:
            stem, num, ext = file_match.groups()
            aliases.add(f"{stem}/{num}.{ext}")
            aliases.add(f"{stem}:{num}.{ext}")
            aliases.add(f"{stem}-{num}.{ext}")
            aliases.add(f"{stem.upper()}_{num}.{ext}")
            aliases.add(f"{stem.lower()}_{num}.{ext}")

        parts = canonical.split("_")
        if len(parts) >= 2:
            aliases.add(".".join(parts))
            aliases.add("/".join(parts))
            aliases.add(":".join(parts))

        aliases = {a for a in aliases if a and a != canonical + "_bak"}
        return sorted(aliases)

    def _make_similar_entity(self, canonical: str, category: Optional[str] = None) -> str:
        if category:
            base_wrong = self._make_entity(category)
        else:
            base_wrong = canonical

        candidates = {
            base_wrong + "_old",
            base_wrong + "_bak",
            base_wrong.replace("_", "-", 1),
            base_wrong.replace("_", "__", 1),
            base_wrong[:-1] + str(random.randint(0, 9)) if len(base_wrong) > 5 else base_wrong + "_1",
            canonical + "_shadow",
            canonical + "_legacy",
            }
        return random.choice(list(candidates))

    def _pick_alias(self, canonical: str, alias_map: Dict[str, List[str]]) -> str:
        aliases = alias_map.get(canonical, [canonical])
        return random.choice(aliases)

    # -------------------------------------------------------------------------
    # Formatting facts / noise
    # -------------------------------------------------------------------------

    def _generate_noise_block(self, size_chars: int) -> str:
        buf: List[str] = []
        current = 0

        while current < size_chars:
            tpl = random.choice(self.NOISE_PHRASES)
            line = tpl.format(
                pid=random.randint(1000, 99999),
                code=random.randint(100, 99999),
                checkpoint=random.randint(10, 999),
                uid=f"{random.randint(0, 16**8 - 1):08x}",
                ticket=f"INC-{random.randint(10000, 99999)}",
                cost=random.randint(10, 9999),
                build=f"{random.randint(1, 9)}.{random.randint(0, 20)}.{random.randint(0, 99)}",
                patch=f"p{random.randint(1, 30)}",
                latency=random.randint(10, 9000),
                samples=random.randint(1, 999),
                retry=random.randint(0, 9),
                shard=random.randint(1, 256),
                epoch=random.randint(1, 999),
                seq=random.randint(100000, 999999),
                window=f"{random.randint(1, 48)}h",
                rate=f"{random.randint(10, 999)}tps",
                checksum=f"{random.randint(0, 16**10 - 1):010x}",
                branch=random.choice(["north", "prod", "hotfix", "legacy", "blue", "green"]),
                scope=random.choice(self.SCOPES),
                target=random.choice(["queue", "mirror", "node", "vault", "profile", "router"]),
                word=random.choice(self.BUZZWORDS),
                legacy_code=random.randint(10000, 99999),
            )
            buf.append(line)
            current += len(line) + 1

        return "\n".join(buf)

    def _format_alias_fact(self, canonical: str, alias: str, ts: str) -> str:
        templates = [
            lambda: f"[ALIAS] ts={ts} canonical='{canonical}' aka='{alias}' status=active scope=prod",
            lambda: f'{{ "type": "alias_map", "ts": "{ts}", "canonical": "{canonical}", "alias": "{alias}", "status": "active", "scope": "prod" }}',
            lambda: f"# Справка: объект {canonical} может встречаться как {alias} (актуально на {ts}, scope=prod)",
            lambda: f"INSERT INTO aliases (canonical, alias, ts, status, scope) VALUES ('{canonical}', '{alias}', '{ts}', 'active', 'prod');",
            lambda: f"Тема: alias mapping\nДля внутреннего контура {canonical} == {alias}; запись действительна с {ts}; scope=prod.",
            lambda: f"{ts} | alias | canonical={canonical} | alias={alias} | status=active | scope=prod",
        ]
        return random.choice(templates)()

    def _format_edge_fact(self, fact: Dict[str, Any], alias_map: Dict[str, List[str]]) -> str:
        src = fact["src"]
        dst = fact["dst"]

        if random.random() < 0.70 and src in alias_map:
            src = self._pick_alias(src, alias_map)

        if isinstance(dst, str) and not dst.isdigit() and random.random() < 0.65 and dst in alias_map:
            dst = self._pick_alias(dst, alias_map)

        relation = fact["relation"]
        ts = fact["ts"]
        status = fact["status"]
        priority = fact["priority"]
        scope = fact["scope"]

        templates = [
            lambda: (
                f"[AUDIT] ts={ts} :: src='{src}'; rel='{relation}'; dst='{dst}'; "
                f"status={status}; priority={priority}; scope={scope}"
            ),
            lambda: (
                f'{{ "entity": "{src}", "ref": {{"kind": "{relation}", "value": "{dst}"}}, '
                f'"status": "{status}", "priority": "{priority}", "scope": "{scope}", "ts": "{ts}" }}'
            ),
            lambda: (
                f"# NOTE {ts}: объект '{src}' имеет связь -> '{dst}' "
                f"(тип={relation}, status={status}, priority={priority}, scope={scope})"
            ),
            lambda: (
                f"Тема: обновление маршрута\nНа {ts} объект {src} {relation} {dst}. "
                f"Статус={status}; приоритет={priority}; scope={scope}."
            ),
            lambda: (
                f"INSERT INTO links (src, relation, dst, status, priority, scope, ts) VALUES "
                f"('{src}', '{relation}', '{dst}', '{status}', '{priority}', '{scope}', '{ts}');"
            ),
            lambda: (
                f"{ts} | src={src} | rel={relation} | dst={dst} | status={status} | priority={priority} | scope={scope}"
            ),
            lambda: (
                f"mail: {src} -> {dst}; relation={relation}; flags=status:{status},priority:{priority},scope:{scope}; ts={ts}"
            ),
        ]
        return random.choice(templates)()

    # -------------------------------------------------------------------------
    # Scenario construction
    # -------------------------------------------------------------------------

    def _select_template(self, template_bias: int) -> List[Dict[str, str]]:
        if template_bias <= 0:
            return random.choice(self.CHAIN_TEMPLATES)
        return random.choice(self.CHAIN_TEMPLATES[1:])

    def _build_main_chain(
            self,
            template: List[Dict[str, str]],
            cutoff_dt: datetime
    ) -> Tuple[List[Dict[str, Any]], List[str], str, str]:
        chain_edges: List[Dict[str, Any]] = []
        chain_nodes: List[str] = []

        first_cat = template[0]["src_cat"]
        start_obj = self._make_entity(first_cat)
        chain_nodes.append(start_obj)
        current = start_obj

        for idx, step in enumerate(template):
            if step["dst_cat"] == "code":
                dst = self._make_entity("code")
                last_node = current
            else:
                dst = self._make_entity(step["dst_cat"])
                last_node = ""

            ts = self._random_timestamp(
                base=cutoff_dt - timedelta(days=1),
                days_back_min=0,
                days_back_max=18
            )

            edge = {
                "src": current,
                "dst": dst,
                "relation": step["relation"],
                "status": "active",
                "priority": "primary",
                "scope": "prod",
                "ts": ts,
                "is_decoy": False,
                "step_index": idx,
            }
            chain_edges.append(edge)

            if step["dst_cat"] != "code":
                chain_nodes.append(dst)

            current = dst

        final_code = chain_edges[-1]["dst"]
        if not last_node:
            last_node = chain_nodes[-1]

        return chain_edges, chain_nodes, final_code, last_node

    def _compute_control_sum(self, chain_nodes: List[str]) -> int:
        return sum(self._extract_numeric_suffix(node) for node in chain_nodes) % 997

    def _make_decoys_for_edge(
            self,
            edge: Dict[str, Any],
            step: Dict[str, str],
            cutoff_dt: datetime,
            decoys_per_edge: int,
            main_nodes: List[str]
    ) -> List[Dict[str, Any]]:
        decoys: List[Dict[str, Any]] = []
        wrong_dst_cat = step["dst_cat"] if step["dst_cat"] != "code" else "code"

        for i in range(decoys_per_edge):
            mode = i % 5

            if wrong_dst_cat == "code":
                wrong_dst = str(random.randint(10000, 99999))
                while wrong_dst == edge["dst"]:
                    wrong_dst = str(random.randint(10000, 99999))
            else:
                if random.random() < 0.45:
                    wrong_dst = self._make_similar_entity(edge["dst"], wrong_dst_cat)
                else:
                    wrong_dst = self._make_entity(wrong_dst_cat)
                while wrong_dst in main_nodes or wrong_dst == edge["dst"]:
                    wrong_dst = self._make_entity(wrong_dst_cat)

            if mode == 0:
                status, priority, scope = "active", "secondary", "prod"
                ts = self._random_timestamp(base=cutoff_dt - timedelta(days=2), days_back_min=0, days_back_max=60)
            elif mode == 1:
                status, priority, scope = "deprecated", "primary", "prod"
                ts = self._random_timestamp(base=cutoff_dt - timedelta(days=2), days_back_min=10, days_back_max=110)
            elif mode == 2:
                status, priority, scope = "active", "primary", random.choice(["staging", "dev", "qa"])
                ts = self._random_timestamp(base=cutoff_dt - timedelta(days=2), days_back_min=0, days_back_max=40)
            elif mode == 3:
                status, priority, scope = "active", "primary", "prod"
                ts = self._random_timestamp(base=cutoff_dt + timedelta(days=1), days_back_min=1, days_back_max=15, future=True)
            else:
                status, priority, scope = "revoked", "secondary", "prod"
                ts = self._random_timestamp(base=cutoff_dt - timedelta(days=5), days_back_min=0, days_back_max=90)

            decoys.append({
                "src": edge["src"],
                "dst": wrong_dst,
                "relation": edge["relation"],
                "status": status,
                "priority": priority,
                "scope": scope,
                "ts": ts,
                "is_decoy": True,
                "step_index": edge["step_index"],
            })

        return decoys

    def _make_cross_links(
            self,
            chain_nodes: List[str],
            chain_edges: List[Dict[str, Any]],
            cutoff_dt: datetime,
            cross_links: int
    ) -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        available_relations = [edge["relation"] for edge in chain_edges]

        for _ in range(cross_links):
            src = random.choice(chain_nodes)
            relation = random.choice(available_relations)

            wrong_target_type = random.choice(["module", "config", "service", "gateway", "location", "storage", "vault", "person"])
            dst = self._make_entity(wrong_target_type)
            if random.random() < 0.35:
                dst = self._make_similar_entity(dst, wrong_target_type)

            result.append({
                "src": src,
                "dst": dst,
                "relation": relation,
                "status": random.choice(["draft", "revoked", "deprecated", "active"]),
                "priority": random.choice(["secondary", "secondary", "primary"]),
                "scope": random.choice(self.SCOPES),
                "ts": self._random_timestamp(base=cutoff_dt - timedelta(days=1), days_back_min=0, days_back_max=150),
                "is_decoy": True,
                "step_index": -1,
            })

        return result

    def _build_alias_map(self, canonical_nodes: List[str]) -> Dict[str, List[str]]:
        alias_map: Dict[str, List[str]] = {}
        for node in canonical_nodes:
            alias_map[node] = self._make_aliases(node)
        return alias_map

    def _build_alias_facts(
            self,
            alias_map: Dict[str, List[str]],
            cutoff_dt: datetime,
            alias_facts_per_node: int
    ) -> List[str]:
        facts: List[str] = []

        for canonical, aliases in alias_map.items():
            candidates = [a for a in aliases if a != canonical]
            random.shuffle(candidates)
            chosen = candidates[:alias_facts_per_node]

            for alias in chosen:
                ts = self._random_timestamp(base=cutoff_dt - timedelta(days=1), days_back_min=0, days_back_max=40)
                facts.append(self._format_alias_fact(canonical, alias, ts))

        return facts

    def _assemble_items(
            self,
            config: Dict[str, Any]
    ) -> Tuple[List[str], Dict[str, str], Dict[str, Any]]:
        cutoff_dt = datetime(2026, 3, 20, 18, 0, 0)
        template = self._select_template(config["template_bias"])

        chain_edges, chain_nodes, final_code, last_node = self._build_main_chain(template, cutoff_dt)
        control_sum = self._compute_control_sum(chain_nodes)
        path_len = len(template)

        expected_fields = {
            "final_code": str(final_code),
            "path_len": str(path_len),
            "control_sum": str(control_sum),
            "last_node": last_node,
        }

        alias_map = self._build_alias_map(chain_nodes)

        alias_facts = self._build_alias_facts(
            alias_map=alias_map,
            cutoff_dt=cutoff_dt,
            alias_facts_per_node=config["alias_facts_per_node"]
        )

        all_edges: List[Dict[str, Any]] = list(chain_edges)

        for edge, step in zip(chain_edges, template):
            all_edges.extend(
                self._make_decoys_for_edge(
                    edge=edge,
                    step=step,
                    cutoff_dt=cutoff_dt,
                    decoys_per_edge=config["decoys_per_edge"],
                    main_nodes=chain_nodes
                )
            )

        all_edges.extend(
            self._make_cross_links(
                chain_nodes=chain_nodes,
                chain_edges=chain_edges,
                cutoff_dt=cutoff_dt,
                cross_links=config["cross_links"]
            )
        )

        edge_texts = [self._format_edge_fact(edge, alias_map) for edge in all_edges]
        all_structured_items = alias_facts + edge_texts
        random.shuffle(all_structured_items)

        metadata = {
            "cutoff_ts": cutoff_dt.strftime(self.DATE_FORMAT),
            "start_object": chain_nodes[0],
            "chain_nodes": chain_nodes,
            "final_code": final_code,
            "path_len": path_len,
            "control_sum": control_sum,
            "last_node": last_node,
            "template_len": len(template),
            "context_k": config["context_k"],
            "rules": {
                "status": "active",
                "scope": "prod",
                "ts_lte": cutoff_dt.strftime(self.DATE_FORMAT),
                "priority": "prefer primary, if multiple remain choose latest ts",
            }
        }

        return all_structured_items, expected_fields, metadata

    # -------------------------------------------------------------------------
    # Public API
    # -------------------------------------------------------------------------

    def generate(self) -> Dict[str, Any]:
        if self.current_test_index >= len(self.test_plan):
            self.current_test_index = 0

        config = self.test_plan[self.current_test_index]
        self.current_test_index += 1

        structured_items, expected_fields, metadata = self._assemble_items(config)

        total_chars = config["context_k"] * 1024 * 4
        approx_structured_size = sum(len(item) for item in structured_items)
        remaining_for_noise = max(total_chars - approx_structured_size, total_chars // 2)

        noise_blocks_count = len(structured_items) + 1
        avg_noise_size = max(180, remaining_for_noise // noise_blocks_count)

        haystack_parts: List[str] = []
        for item in structured_items:
            haystack_parts.append(self._generate_noise_block(avg_noise_size))
            haystack_parts.append("\n\n")
            haystack_parts.append(item)
            haystack_parts.append("\n\n")
        haystack_parts.append(self._generate_noise_block(avg_noise_size))

        full_text = "".join(haystack_parts)
        expected_output = self._format_answer_string(expected_fields)
        start_object = metadata["start_object"]
        cutoff_ts = metadata["cutoff_ts"]

        prompt = (
            "Система: Ты старший аналитик инцидентов. "
            "Ниже находится большой архив логов, писем, SQL-фрагментов, audit-записей и справочных заметок.\n\n"
            "Тебе нужно восстановить только ОДИН корректный путь от стартового объекта до финального секретного кода.\n\n"
            "Строгие правила отбора фактов:\n"
            "1. Используй только записи со status=active.\n"
            "2. Используй только записи со scope=prod.\n"
            f"3. Используй только записи с timestamp <= {cutoff_ts}.\n"
            "4. Если после фильтрации у одного и того же src и relation осталось несколько записей, выбирай priority=primary.\n"
            "5. Если после этого осталось несколько primary-записей, выбирай запись с самым поздним timestamp.\n"
            "6. Один и тот же объект может встречаться под разными alias. Алиасы относятся к одному каноническому объекту.\n"
            "7. Игнорируй deprecated, revoked, draft, а также future-записи после cutoff.\n"
            "8. Путь заканчивается тогда, когда встречается relation 'имеет секретный код' и target является числом.\n"
            "9. CONTROL_SUM = сумма всех числовых суффиксов канонических узлов ПРАВИЛЬНОГО пути "
            "(без финального кода), по модулю 997.\n"
            "10. PATH_LEN = число переходов от стартового объекта до финального кода включительно.\n"
            "11. LAST_NODE = последний канонический узел перед финальным кодом.\n\n"
            "Верни только одну строку СТРОГО в таком формате:\n"
            "FINAL_CODE=<число>;PATH_LEN=<число>;CONTROL_SUM=<число>;LAST_NODE=<каноническое_имя>\n\n"
            f"Стартовый объект: {start_object}\n"
            f"Контрольная дата расследования: {cutoff_ts}\n\n"
            "--- НАЧАЛО АРХИВА ---\n"
            f"{full_text}\n"
            "--- КОНЕЦ АРХИВА ---\n\n"
            f"Вопрос: Начиная с объекта '{start_object}', восстанови корректный путь по правилам выше и верни итог только в заданном формате.\n"
            "Ответ:"
        )

        return {
            "prompt": prompt,
            "expected_output": expected_output,
            "test_name": config["test_id"],
            "metadata": metadata
        }