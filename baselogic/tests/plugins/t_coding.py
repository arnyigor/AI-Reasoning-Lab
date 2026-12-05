"""
Единый генератор задач категории «программирование» (P2.1).

Публичный генератор один — ``CodingTaskGenerator``. Внутри — семейства и шаблоны
из ``coding/templates.py``; отдельными плагинами они не регистрируются.

Семейства:

* ``component`` — ``cart`` (L1): корзина покупок.
* ``application`` — ``inventory``, ``scheduler``, ``booking`` (L1–L3): сервисы с
  состоянием, многофайловым решением и персистентностью на L3.

Кейс строится детерминированно: seed и индекс кейса задают спецификацию (правила,
варианты бизнес-логики) и сценарий операций. Эталонные значения считаются на
хосте доверенным валидатором — модель их не видит.
"""

from __future__ import annotations

import os
import random
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from baselogic.core.generated_case import (
    STATUS_FAIL,
    STATUS_INFRA_ERROR,
    STATUS_INVALID_CASE,
    STATUS_NOT_VERIFIED,
    VerificationResult,
    derive_seed,
)
from baselogic.core.validated_execution import run_validated_python
from baselogic.tests.abstract_test_generator import AbstractTestGenerator
from baselogic.tests.plugins.coding.contracts import (
    DIFFICULTIES,
    Invariant,
    is_reserved_file,
    Operation,
    ProblemSpecification,
    PromptBuilder,
    ReferenceOracle,
    ScoringPolicy,
    files_from_answer,
)
from baselogic.tests.plugins.coding.manifest import (
    GENERATOR_VERSION,
    build_case_parts,
    load_manifest,
    manifest_pairs,
)
from baselogic.tests.plugins.coding.templates import (
    MATRIX,
    TEMPLATES,
    get_template,
)

#: Переменная окружения с путём к манифесту (пилотный набор).
MANIFEST_ENV = "BC_CODING_MANIFEST"

_FENCE_RE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)


def _strip_fences(text: str) -> str:
    matches = _FENCE_RE.findall(text or "")
    if matches:
        return "\n".join(block.strip("\n") for block in matches)
    return (text or "").strip()


def _spec_to_dict(spec: ProblemSpecification) -> Dict[str, Any]:
    return {
        "template_id": spec.template_id,
        "template_version": spec.template_version,
        "family": spec.family,
        "difficulty": spec.difficulty,
        "title": spec.title,
        "interface": spec.interface,
        "rules": dict(spec.rules),
        "edge_rules": list(spec.edge_rules),
        "entities": dict(spec.entities),
        "requires_multi_file": spec.requires_multi_file,
        "requires_persistence": spec.requires_persistence,
        "state_file": spec.state_file,
        "func_name": spec.func_name,
    }


def _spec_from_dict(payload: Dict[str, Any]) -> ProblemSpecification:
    return ProblemSpecification(
        template_id=payload["template_id"],
        template_version=payload["template_version"],
        family=payload["family"],
        difficulty=payload["difficulty"],
        title=payload.get("title", ""),
        interface=payload.get("interface", ""),
        rules=payload.get("rules", {}),
        edge_rules=tuple(payload.get("edge_rules", ())),
        entities=payload.get("entities", {}),
        requires_multi_file=bool(payload.get("requires_multi_file")),
        requires_persistence=bool(payload.get("requires_persistence")),
        state_file=payload.get("state_file", "state.json"),
        func_name=payload.get("func_name", "solve"),
    )


def _manifest_provenance(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Поля манифеста для записи результата (Coverage и версии)."""
    provenance: Dict[str, Any] = {}
    if payload.get("manifest_id"):
        provenance["manifest_id"] = payload["manifest_id"]
        provenance["manifest_pairs"] = int(payload.get("manifest_pairs") or 0)
        provenance["manifest_case_id"] = payload.get("manifest_case_id")
    if payload.get("generator_version"):
        provenance["generator_version"] = payload["generator_version"]
    return provenance


def _ops_from_payload(ops: Sequence[Dict[str, Any]]) -> List[Operation]:
    return [
        Operation(
            op_id=int(op["op_id"]),
            args=tuple(op.get("args", ())),
            kind=op.get("kind", "random"),
        )
        for op in ops
    ]


class CodingTaskGenerator(AbstractTestGenerator):
    """Один публичный генератор задач программирования."""

    def __init__(
        self,
        test_id: str = "t_coding",
        seed: Optional[int] = None,
        *,
        template_id: Optional[str] = None,
        difficulty: Optional[str] = None,
        family: Optional[str] = None,
        manifest_path: Optional[str] = None,
    ):
        super().__init__(test_id, seed=seed)
        self.prompt_builder = PromptBuilder()
        self.scoring = ScoringPolicy()
        # Манифест фиксирует набор кейсов: seed, порядок, версии. Все модели,
        # прогоняемые с одним манифестом, получают идентичные задания.
        resolved_manifest = manifest_path or os.environ.get(MANIFEST_ENV)
        self.manifest: Optional[Dict[str, Any]] = (
            load_manifest(resolved_manifest) if resolved_manifest else None
        )
        if self.manifest is not None:
            self.seed = int(self.manifest["seed"])
        self.plan: Tuple[Tuple[str, str], ...] = self._build_plan(
            template_id=template_id, difficulty=difficulty, family=family
        )

    def _build_plan(
        self,
        *,
        template_id: Optional[str],
        difficulty: Optional[str],
        family: Optional[str],
    ) -> Tuple[Tuple[str, str], ...]:
        if template_id is not None:
            get_template(template_id)  # неизвестный шаблон — явная ошибка
            levels = (difficulty,) if difficulty else \
                tuple(level for tid, level in MATRIX if tid == template_id)
            return tuple((template_id, level) for level in levels)
        if difficulty is not None and difficulty not in DIFFICULTIES:
            raise ValueError(f"неизвестный уровень сложности: {difficulty}")
        plan = [
            (tid, level)
            for tid, level in MATRIX
            if (family is None or TEMPLATES[tid].family == family)
            and (difficulty is None or level == difficulty)
        ]
        if not plan:
            raise ValueError(
                f"нет шаблонов под условия family={family!r}, difficulty={difficulty!r}"
            )
        return tuple(plan)

    # --- генерация ---------------------------------------------------------

    def generate(self) -> Dict[str, Any]:
        manifest_case: Optional[Dict[str, Any]] = None
        if self.manifest is not None:
            cases = self.manifest["cases"]
            manifest_case = cases[self._case_index % len(cases)]
            template_id = manifest_case["template_id"]
            difficulty = manifest_case["difficulty"]
            case_index = int(manifest_case["case_index"])
        else:
            template_id, difficulty = self.plan[self._case_index % len(self.plan)]
            case_index = self._case_index
        self._case_index += 1

        spec, ops, prompt = build_case_parts(self.seed, template_id, difficulty, case_index)
        spec_dict = _spec_to_dict(spec)

        payload: Dict[str, Any] = {
            "template_id": template_id,
            "template_version": spec.template_version,
            "family": spec.family,
            "difficulty": difficulty,
            "seed": self.seed,
            "case_index": case_index,
            "generator_version": GENERATOR_VERSION,
            "spec": spec_dict,
            "spec_fingerprint": spec.fingerprint(),
            "ops": [op.to_payload() for op in ops],
        }
        if manifest_case is not None:
            payload.update(
                {
                    "manifest_id": self.manifest["manifest_id"],
                    "manifest_pairs": manifest_pairs(self.manifest),
                    "manifest_case_id": manifest_case["case_id"],
                    "prompt_sha256": manifest_case["prompt_sha256"],
                }
            )
        return {"prompt": prompt, "expected_output": payload}

    # --- проверка ----------------------------------------------------------

    def verify(self, llm_output: str, expected_output: Any) -> Dict[str, Any]:
        payload = expected_output or {}
        try:
            spec = _spec_from_dict(payload["spec"])
            ops = _ops_from_payload(payload["ops"])
        except Exception as exc:  # noqa: BLE001 — повреждённый кейс, не вина модели
            return self._result(
                VerificationResult.not_verified(
                    f"кейс повреждён: {exc}", diagnostics={"level": "case"}
                ),
                payload,
            )

        template = get_template(spec.template_id)
        expected_trace, oracle_error = self._expected_trace(template, spec, ops)
        if oracle_error is not None:
            return self._result(
                VerificationResult(
                    status=STATUS_INVALID_CASE,
                    score=0.0,
                    diagnostics={"level": "oracle", "reason": f"эталон не воспроизводится: {oracle_error}"},
                ),
                payload,
            )
        invariant_problem = self._check_invariants(template, spec, ops, expected_trace)
        if invariant_problem is not None:
            return self._result(
                VerificationResult(
                    status=STATUS_INVALID_CASE,
                    score=0.0,
                    diagnostics={
                        "level": "invariant",
                        "reason": f"эталон нарушает инвариант: {invariant_problem}",
                    },
                ),
                payload,
            )

        files = files_from_answer(_strip_fences(llm_output), spec)
        if files is not None:
            reserved = sorted(name for name in files if is_reserved_file(name))
            if reserved:
                return self._result(
                    VerificationResult.failed(
                        f"ответ определяет служебные файлы валидатора: {reserved}",
                        diagnostics={"level": "extraction", "reserved_files": reserved},
                    ),
                    payload,
                )
        if files is None:
            reason = (
                "требуется многофайловое решение (маркеры # === FILE: ... ===)"
                if spec.requires_multi_file
                else "не удалось извлечь код из ответа"
            )
            return self._result(
                VerificationResult.failed(reason, diagnostics={"level": "extraction"}),
                payload,
            )

        report = run_validated_python(
            code="",
            ops=[op.to_payload() for op in ops],
            oracle=lambda op: expected_trace[op["op_id"]],
            files=files,
            func_name=spec.func_name,
            timeout_s=45.0 if spec.requires_persistence else 30.0,
            memory_mb=512,
            persist_batches=2 if spec.requires_persistence else 1,
        )

        if report.status in (STATUS_INFRA_ERROR, STATUS_INVALID_CASE):
            return self._result(
                VerificationResult(
                    status=report.status,
                    score=0.0,
                    diagnostics={
                        **report.execution,
                        "level": "execution",
                        "validator_status": report.status,
                        "execution_status": report.execution.get("status"),
                    },
                ),
                payload,
            )

        failed_ids = [
            mismatch["op_id"]
            for mismatch in report.mismatches
            if isinstance(mismatch.get("op_id"), int)
        ]
        execution_ok = report.execution.get("status") == "OK"
        status, score = self.scoring.compute(
            ops, failed_ids, str(report.execution.get("status")), execution_ok
        )
        result = VerificationResult(
            status=status,
            score=score,
            checks=[
                {"check": "ops_total", "value": report.total},
                {"check": "ops_passed", "value": report.passed},
                {"check": "runtime_status", "value": report.execution.get("status")},
            ],
            diagnostics={
                "level": "functional",
                "mismatches": report.mismatches[:10],
                "anomalies": report.diagnostics.get("anomalies", {}),
                "execution_status": report.execution.get("status"),
                "execution_backend": report.execution.get("backend"),
                "isolation_level": report.execution.get("isolation"),
                "unsafe_execution": bool(report.execution.get("unsafe", False)),
                "stderr_preview": str(report.execution.get("stderr", ""))[:400],
                **_manifest_provenance(payload),
            },
        )
        return self._result(result, payload)

    # --- помощники ---------------------------------------------------------

    def _expected_trace(self, template, spec, ops):
        oracle = ReferenceOracle(template.reference_files(spec), func_name=spec.func_name)
        return oracle.replay(ops)

    @staticmethod
    def _check_invariants(template, spec, ops, trace) -> Optional[str]:
        for invariant in template.invariants(spec):
            problem = invariant.check(trace, ops, spec)
            if problem:
                return f"{invariant.name}: {problem}"
        return None

    @staticmethod
    def _result(result: VerificationResult, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Единый формат ответа с провенансом задачи (family/template/level)."""
        data = result.to_verify_dict()
        provenance = {
            "test_family": payload.get("family"),
            "template_id": payload.get("template_id"),
            "template_version": payload.get("template_version"),
            "difficulty": payload.get("difficulty"),
            "generator_version": GENERATOR_VERSION,
        }
        data.update(provenance)
        data["details"].update(provenance)
        return data
