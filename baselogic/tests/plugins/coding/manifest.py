"""
Манифест пилотного набора и сборка кейса из его полей.

Манифест — сериализуемое описание набора: шаблоны, уровни, seed и индексы кейсов.
По нему любой прогон воспроизводит те же prompt, спецификации и скрытые проверки.

Инварианты:

* состав набора фиксирован (10 пар шаблон-уровень × 2 варианта = 20 кейсов);
* каждая пара содержит оба варианта бизнес-правила, если у шаблона их два;
* версии генератора, шаблонов, валидатора и политики оценки попадают в манифест,
  поэтому результаты разных версий не смешиваются.
"""

from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from baselogic.core.validated_execution import VALIDATOR_VERSION
from baselogic.tests.plugins.coding.contracts import (
    SCORING_POLICY_VERSION,
    PromptBuilder,
    ProblemSpecification,
)
from baselogic.tests.plugins.coding.templates import MATRIX, TEMPLATES, get_template

#: Версия генератора: любое изменение правил/сценариев обязано её поднять.
GENERATOR_VERSION = "2.2.0"

PILOT_SEED = 20260101
MANIFEST_SCHEMA_VERSION = 1
DEFAULT_CASES_PER_PAIR = 2
#: Сколько индексов кейсов перебирать, подбирая второй вариант бизнес-правила.
VARIANT_SEARCH_LIMIT = 24

#: Поля спецификации, которые задают вариант бизнес-правила.
_VARIANT_KEYS = ("policy", "rounding", "tie_break", "overlap")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def derive_case_seed(seed: int, template_id: str, difficulty: str, case_index: int) -> int:
    """
    Seed спецификации. Явно включает версию генератора: смена методологии
    меняет и кейсы, поэтому старые записи не могут смешаться с новыми.
    """
    payload = f"{seed}|{GENERATOR_VERSION}|{template_id}|{difficulty}|{case_index}"
    return int(hashlib.sha256(payload.encode("utf-8")).hexdigest()[:15], 16)


def build_case_parts(
    seed: int,
    template_id: str,
    difficulty: str,
    case_index: int,
) -> Tuple[ProblemSpecification, Sequence[Any], str]:
    """Собирает спецификацию, сценарий и prompt кейса (детерминированно)."""
    template = get_template(template_id)
    spec_seed = derive_case_seed(seed, template_id, difficulty, case_index)
    spec = template.build_spec(random.Random(spec_seed), difficulty)
    scenario_seed = int(
        hashlib.sha256(f"{spec_seed}|scenario".encode("utf-8")).hexdigest()[:15], 16
    )
    ops = template.build_scenario(
        spec, random.Random(scenario_seed), template.scenario_size(difficulty)
    )
    prompt = PromptBuilder().build(spec)
    return spec, ops, prompt


def variant_of(spec: ProblemSpecification) -> str:
    """Подпись варианта бизнес-правила (по нему проверяется покрытие обоих)."""
    parts = [f"{key}={spec.entities[key]}" for key in _VARIANT_KEYS if key in spec.entities]
    return "|".join(parts) if parts else "default"


def _case_entry(
    manifest_id: str,
    index: int,
    seed: int,
    template_id: str,
    difficulty: str,
    case_index: int,
) -> Dict[str, Any]:
    spec, ops, prompt = build_case_parts(seed, template_id, difficulty, case_index)
    return {
        "case_id": f"{manifest_id}:{index:02d}",
        "index": index,
        "template_id": template_id,
        "template_version": spec.template_version,
        "family": spec.family,
        "difficulty": difficulty,
        "seed": seed,
        "case_index": case_index,
        "variant": variant_of(spec),
        "spec_fingerprint": spec.fingerprint(),
        "prompt_sha256": _sha256(prompt),
        "scenario_sha256": _sha256(
            json.dumps([op.to_payload() for op in ops], ensure_ascii=False, sort_keys=True)
        ),
        "ops_count": len(ops),
        "required_commands": sorted(spec.rules),
        "requires_multi_file": bool(spec.requires_multi_file),
        "requires_persistence": bool(spec.requires_persistence),
    }


def build_manifest(
    seed: int = PILOT_SEED,
    cases_per_pair: int = DEFAULT_CASES_PER_PAIR,
) -> Dict[str, Any]:
    """
    Собирает манифест: по `cases_per_pair` кейсов на каждую пару (шаблон, уровень).

    Второй (и последующие) кейсы пары подбираются так, чтобы вариант
    бизнес-правила отличался от уже выбранного: покрытие обоих вариантов
    обеспечивается манифестом, а не случайностью.
    """
    header = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "purpose": "pilot_calibration",
        "seed": int(seed),
        "cases_per_pair": int(cases_per_pair),
        "generator_version": GENERATOR_VERSION,
        "validator_version": VALIDATOR_VERSION,
        "scoring_policy_version": SCORING_POLICY_VERSION,
        "template_versions": {tid: template.version for tid, template in TEMPLATES.items()},
        "pairs": [[tid, difficulty] for tid, difficulty in MATRIX],
    }
    # manifest_id считается по заголовку: одинаковый заголовок -> одинаковый набор.
    manifest_id = _sha256(json.dumps(header, ensure_ascii=False, sort_keys=True))[:16]
    header["manifest_id"] = manifest_id

    cases: List[Dict[str, Any]] = []
    for template_id, difficulty in MATRIX:
        chosen: List[Tuple[int, str]] = []
        for case_index in range(VARIANT_SEARCH_LIMIT * 4):
            if len(chosen) >= cases_per_pair:
                break
            spec, _ops, _prompt = build_case_parts(seed, template_id, difficulty, case_index)
            variant = variant_of(spec)
            if any(existing == variant for _index, existing in chosen):
                continue
            chosen.append((case_index, variant))
        # Если вариантов меньше, чем кейсов на пару, добираем соседние индексы.
        case_index = 0
        while len(chosen) < cases_per_pair:
            if all(case_index != existing for existing, _variant in chosen):
                spec, _ops, _prompt = build_case_parts(seed, template_id, difficulty, case_index)
                chosen.append((case_index, variant_of(spec)))
            case_index += 1
        for case_index, _variant in chosen:
            cases.append(
                _case_entry(manifest_id, len(cases), seed, template_id, difficulty, case_index)
            )

    return {**header, "cases": cases}


def manifest_index(manifest: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {case["case_id"]: case for case in manifest["cases"]}


def manifest_pairs(manifest: Dict[str, Any]) -> int:
    """Знаменатель Coverage: число пар (шаблон, уровень) в манифесте."""
    return len({(case["template_id"], case["difficulty"]) for case in manifest["cases"]})


def save_manifest(manifest: Dict[str, Any], path: Path | str) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return target


def load_manifest(path: Path | str) -> Dict[str, Any]:
    manifest = json.loads(Path(path).read_text(encoding="utf-8"))
    if manifest.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        raise ValueError(
            f"неподдерживаемая версия манифеста: {manifest.get('schema_version')!r}"
        )
    if manifest.get("generator_version") != GENERATOR_VERSION:
        raise ValueError(
            "манифест собран другой версией генератора "
            f"({manifest.get('generator_version')!r} != {GENERATOR_VERSION!r}); "
            "результаты разных версий смешивать нельзя"
        )
    return manifest


def verify_manifest(manifest: Dict[str, Any]) -> List[str]:
    """
    Проверяет целостность манифеста: хеши prompt/сценария, состав пар и покрытие
    вариантов бизнес-правил. Возвращает список проблем (пустой — всё в порядке).
    """
    problems: List[str] = []
    if manifest.get("manifest_id") != build_manifest(
        manifest.get("seed", PILOT_SEED), manifest.get("cases_per_pair", DEFAULT_CASES_PER_PAIR)
    ).get("manifest_id"):
        problems.append("manifest_id не соответствует заголовку")
    pairs = {(case["template_id"], case["difficulty"]) for case in manifest["cases"]}
    missing = [pair for pair in MATRIX if pair not in pairs]
    if missing:
        problems.append(f"в манифесте нет пар: {missing}")

    variants: Dict[Tuple[str, str], set] = {}
    for case in manifest["cases"]:
        spec, ops, prompt = build_case_parts(
            case["seed"], case["template_id"], case["difficulty"], case["case_index"]
        )
        if _sha256(prompt) != case["prompt_sha256"]:
            problems.append(f"{case['case_id']}: prompt не воспроизводится")
        scenario = _sha256(
            json.dumps([op.to_payload() for op in ops], ensure_ascii=False, sort_keys=True)
        )
        if scenario != case["scenario_sha256"]:
            problems.append(f"{case['case_id']}: сценарий не воспроизводится")
        if spec.fingerprint() != case["spec_fingerprint"]:
            problems.append(f"{case['case_id']}: спецификация не воспроизводится")
        variants.setdefault((case["template_id"], case["difficulty"]), set()).add(
            variant_of(spec)
        )

    for pair, seen in variants.items():
        template = get_template(pair[0])
        cases = [case for case in manifest["cases"] if (case["template_id"], case["difficulty"]) == pair]
        if len(seen) < 2 and len(cases) >= 2:
            # у шаблона может быть единственный вариант правила — тогда это норма
            spec, _ops, _prompt = build_case_parts(
                cases[0]["seed"], pair[0], pair[1], 0
            )
            keys = [key for key in _VARIANT_KEYS if key in spec.entities]
            if keys:
                problems.append(f"{pair}: покрыт только один вариант бизнес-правила: {seen}")
    return problems
