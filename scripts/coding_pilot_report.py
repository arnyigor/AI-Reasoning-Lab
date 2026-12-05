"""
Отчёт по пилотному прогону Coding Generator (Фаза 4).

Считает по манифесту и сырым результатам:

* Pass Rate, Mean Functional Score, Coverage (относительно манифеста);
* разбивку по template / family / difficulty;
* ошибки по классам: компиляция, выполнение, формат ответа, бизнес-правила,
  персистентность, инфраструктура;
* время генерации и токены, если провайдер их вернул.

Запуск:

    python scripts/coding_pilot_report.py --manifest baselogic/tests/plugins/coding/manifests/pilot_20260101.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

RATED = {"PASS", "PARTIAL", "FAIL"}


def load_records(results_dir: Path) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    for path in sorted(results_dir.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, list):
            records.extend(item for item in payload if isinstance(item, dict))
    return records


def load_manifest(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def manifest_matrix(manifest: Dict[str, Any]) -> List[Tuple[str, str]]:
    return sorted({(case["template_id"], case["difficulty"]) for case in manifest["cases"]})


def _details(record: Dict[str, Any]) -> Dict[str, Any]:
    details = record.get("details") or record.get("verification_details") or {}
    return details if isinstance(details, dict) else {}


def classify(record: Dict[str, Any], manifest_case: Optional[Dict[str, Any]]) -> str:
    """Класс ошибки записи (для отчёта)."""
    status = record.get("verification_status") or ""
    if status in {"INFRA_ERROR", "INVALID_CASE", "NOT_VERIFIED"}:
        return "infra"
    details = _details(record)
    level = details.get("level")
    execution = str(details.get("execution_status") or "")
    if level == "extraction":
        return "format"
    if execution == "COMPILE_ERROR" or level == "syntax":
        return "compile"
    if execution in {"TIMEOUT", "MEMORY_LIMIT", "OUTPUT_LIMIT", "PROCESS_LIMIT", "CPU_LIMIT"}:
        return "execution"
    if execution in {"RUNTIME_ERROR", "TESTS_NOT_COMPLETED"}:
        return "runtime"
    if level in {"oracle", "invariant", "case"}:
        return "infra"
    if level == "functional":
        mismatches = details.get("mismatches") or []
        if manifest_case and manifest_case.get("requires_persistence") and mismatches:
            chunk = (int(manifest_case.get("ops_count") or 0) + 1) // 2
            if any(int(item.get("op_id", -1)) >= chunk for item in mismatches):
                return "persistence"
        return "business_rule"
    if level in {"structure", "execution"}:
        return "business_rule"
    return "other"


def summarise(records: List[Dict[str, Any]], manifest: Dict[str, Any]) -> Dict[str, Any]:
    cases = {case["case_id"]: case for case in manifest["cases"]}
    matrix = set(manifest_matrix(manifest))
    by_model: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {
            "cases": 0,
            "passed": 0,
            "score_sum": 0.0,
            "pairs": set(),
            "errors": Counter(),
            "templates": defaultdict(lambda: [0, 0.0]),
            "families": defaultdict(lambda: [0, 0.0]),
            "difficulties": defaultdict(lambda: [0, 0.0]),
            "latency_ms": [],
            "tokens": [],
        }
    )

    for record in records:
        manifest_id = record.get("manifest_id")
        case_id = record.get("manifest_case_id")
        if manifest_id and manifest_id != manifest["manifest_id"]:
            continue  # другие версии методологии не смешиваем
        if not manifest_id and not record.get("template_id"):
            continue
        model = str(record.get("model_name") or "unknown")
        stats = by_model[model]
        status = record.get("verification_status")
        if status and status not in RATED:
            stats["errors"][classify(record, cases.get(case_id))] += 1
            continue

        case = cases.get(case_id) or {}
        score = float(record.get("score") or 0.0)
        stats["cases"] += 1
        stats["passed"] += 1 if record.get("is_correct") else 0
        stats["score_sum"] += score
        template_id = case.get("template_id") or record.get("template_id")
        difficulty = case.get("difficulty") or record.get("difficulty")
        family = case.get("family") or record.get("test_family") or "unknown"
        if template_id and difficulty:
            stats["pairs"].add((template_id, difficulty))
        stats["templates"][(template_id, difficulty)][0] += 1
        stats["templates"][(template_id, difficulty)][1] += score
        stats["families"][family][0] += 1
        stats["families"][family][1] += score
        stats["difficulties"][difficulty][0] += 1
        stats["difficulties"][difficulty][1] += score
        if record.get("is_correct") is False:
            stats["errors"][classify(record, case)] += 1
        if record.get("execution_time_ms"):
            stats["latency_ms"].append(float(record["execution_time_ms"]))
        metrics = record.get("performance_metrics") or {}
        if isinstance(metrics, dict):
            tokens = metrics.get("eval_count") or metrics.get("completion_tokens")
            if tokens:
                stats["tokens"].append(int(tokens))

    return {"by_model": by_model, "matrix": matrix}


def render(summary: Dict[str, Any], manifest: Dict[str, Any]) -> str:
    matrix = summary["matrix"]
    lines: List[str] = []
    lines.append(f"# Пилот Coding Generator: {manifest['manifest_id']}")
    lines.append(
        f"версии: генератор {manifest['generator_version']}, валидатор "
        f"{manifest['validator_version']}, scoring {manifest['scoring_policy_version']}"
    )
    lines.append("")

    header = f"{'модель':28} {'кейсов':>6} {'Pass Rate':>10} {'Mean Score':>11} {'Coverage':>9}"
    lines.append(header)
    lines.append("-" * len(header))
    for model, stats in sorted(summary["by_model"].items()):
        cases = stats["cases"] or 1
        pass_rate = stats["passed"] / cases
        mean_score = stats["score_sum"] / cases
        coverage = len(stats["pairs"]) / len(matrix) if matrix else 0.0
        lines.append(
            f"{model[:28]:28} {stats['cases']:>6} {pass_rate:>9.1%} {mean_score:>11.3f} {coverage:>8.0%}"
        )

    for title, key in (("Семейство", "families"), ("Шаблон/уровень", "templates"), ("Уровень", "difficulties")):
        lines.append("")
        lines.append(f"## {title}")
        for model, stats in sorted(summary["by_model"].items()):
            for name, (count, score_sum) in sorted(stats[key].items(), key=lambda item: str(item[0])):
                if isinstance(name, tuple):
                    name = f"{name[0]}/{name[1]}"
                lines.append(
                    f"  {model[:22]:22} {str(name):24} кейсов={count:>3} "
                    f"mean_score={score_sum / count:.3f}"
                )

    lines.append("")
    lines.append("## Ошибки по классам")
    for model, stats in sorted(summary["by_model"].items()):
        errors = stats["errors"]
        if not errors:
            lines.append(f"  {model[:22]:22} без ошибок")
            continue
        detail = ", ".join(f"{name}={count}" for name, count in sorted(errors.items()))
        lines.append(f"  {model[:22]:22} {detail}")

    lines.append("")
    lines.append("## Время и токены")
    for model, stats in sorted(summary["by_model"].items()):
        latency = stats["latency_ms"]
        tokens = stats["tokens"]
        avg_latency = f"{sum(latency) / len(latency):.0f} ms" if latency else "н/д"
        avg_tokens = f"{sum(tokens) / len(tokens):.0f}" if tokens else "н/д"
        lines.append(f"  {model[:22]:22} среднее время={avg_latency:>10} средние токены={avg_tokens}")
    lines.append("")
    lines.append(
        "> PP/TG/TTFT доступны только если провайдер их вернул; "
        "в отчёт попадают поля performance_metrics."
    )
    return "\n".join(lines)


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--manifest",
        default="baselogic/tests/plugins/coding/manifests/pilot_20260101.json",
        help="путь к манифесту пилота",
    )
    parser.add_argument(
        "--results",
        default="results/raw",
        help="каталог с сырыми результатами",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)

    manifest = load_manifest(PROJECT_ROOT / args.manifest)
    records = load_records(PROJECT_ROOT / args.results)
    summary = summarise(records, manifest)
    print(render(summary, manifest))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
