"""
Контракт сгенерированного кейса и унифицированный результат проверки.

Две задачи, которые решает модуль:

1. ``GeneratedCase`` — сериализуемый кейс со стабильным ``case_id``, версией
   генератора и детерминированным seed. Одинаковые параметры генерации дают
   одинаковый ``case_id`` независимо от порядка создания других кейсов.

2. ``VerificationResult`` — единый формат результата: статус
   (PASS / PARTIAL / FAIL / NOT_VERIFIED / INFRA_ERROR), частичный балл 0..1 и
   диагностика. Инфраструктурные статусы не должны попадать в рейтинг модели.
"""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

CASE_SCHEMA_VERSION = 1

# --- статусы проверки --------------------------------------------------------

STATUS_PASS = "PASS"
STATUS_PARTIAL = "PARTIAL"
STATUS_FAIL = "FAIL"
STATUS_NOT_VERIFIED = "NOT_VERIFIED"
STATUS_INFRA_ERROR = "INFRA_ERROR"
# Кейс сам оказался некорректным (например, упал эталон): это не вина модели.
STATUS_INVALID_CASE = "INVALID_CASE"

#: Статусы, которые означают "модель не проверялась" — в рейтинг не входят.
UNRATED_STATUSES = frozenset(
    {STATUS_NOT_VERIFIED, STATUS_INFRA_ERROR, STATUS_INVALID_CASE}
)

#: Все допустимые статусы проверки.
VALID_STATUSES = frozenset(
    {STATUS_PASS, STATUS_PARTIAL, STATUS_FAIL} | set(UNRATED_STATUSES)
)

_MAX_SEED = 2**31 - 1
_MAX_ID_LEN = 16


def derive_seed(base_seed: int, *parts: Any) -> int:
    """
    Детерминированный seed из базового значения и произвольных частей.

    Не зависит от глобального random и от порядка вызовов.
    """
    payload = "|".join(str(part) for part in (int(base_seed),) + tuple(parts))
    digest = hashlib.sha256(payload.encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") % _MAX_SEED


def stable_id(*parts: Any) -> str:
    """Стабильный короткий идентификатор из набора частей."""
    payload = "|".join(str(part) for part in parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:_MAX_ID_LEN]


@dataclass(frozen=True)
class GeneratedCase:
    """Сгенерированный кейс: сериализуемый, с версией и стабильным id."""

    case_id: str
    task_id: str
    generator_version: str
    seed: int
    language: str
    prompt: str
    expected: Dict[str, Any] = field(default_factory=dict)
    metadata: Dict[str, Any] = field(default_factory=dict)
    schema_version: int = CASE_SCHEMA_VERSION

    @classmethod
    def create(
        cls,
        *,
        task_id: str,
        generator_version: str,
        base_seed: int,
        case_index: int,
        language: str,
        prompt: str,
        expected: Optional[Dict[str, Any]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> "GeneratedCase":
        """Создаёт кейс; seed и case_id выводятся из параметров генерации."""
        seed = derive_seed(base_seed, task_id, generator_version, case_index)
        case_id = stable_id(
            "case",
            CASE_SCHEMA_VERSION,
            task_id,
            generator_version,
            seed,
            language,
            prompt,
        )
        return cls(
            case_id=case_id,
            task_id=task_id,
            generator_version=generator_version,
            seed=seed,
            language=language,
            prompt=prompt,
            expected=dict(expected or {}),
            metadata=dict(metadata or {}),
        )

    def rng(self) -> random.Random:
        """Детерминированный RNG, привязанный к seed кейса."""
        return random.Random(self.seed)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "case_id": self.case_id,
            "task_id": self.task_id,
            "generator_version": self.generator_version,
            "seed": self.seed,
            "language": self.language,
            "prompt": self.prompt,
            "expected": self.expected,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "GeneratedCase":
        return cls(
            case_id=data["case_id"],
            task_id=data["task_id"],
            generator_version=data["generator_version"],
            seed=int(data["seed"]),
            language=data["language"],
            prompt=data["prompt"],
            expected=dict(data.get("expected") or {}),
            metadata=dict(data.get("metadata") or {}),
            schema_version=int(data.get("schema_version", CASE_SCHEMA_VERSION)),
        )

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_json(cls, payload: str) -> "GeneratedCase":
        return cls.from_dict(json.loads(payload))


@dataclass(frozen=True)
class VerificationResult:
    """Результат проверки кейса с частичным баллом и диагностическим статусом."""

    status: str
    score: float = 0.0
    checks: List[Dict[str, Any]] = field(default_factory=list)
    diagnostics: Dict[str, Any] = field(default_factory=dict)
    reason: str = ""

    def __post_init__(self) -> None:
        if self.status not in VALID_STATUSES:
            raise ValueError(f"неизвестный статус проверки: {self.status!r}")
        if not 0.0 <= float(self.score) <= 1.0:
            raise ValueError(f"балл должен быть в диапазоне 0..1, получено {self.score}")

    # --- фабрики ---------------------------------------------------------

    @classmethod
    def passed(cls, checks: Optional[Iterable[Dict[str, Any]]] = None, diagnostics=None) -> "VerificationResult":
        return cls(
            status=STATUS_PASS,
            score=1.0,
            checks=list(checks or []),
            diagnostics=dict(diagnostics or {}),
        )

    @classmethod
    def partial(
        cls,
        score: float,
        checks: Optional[Iterable[Dict[str, Any]]] = None,
        diagnostics=None,
        reason: str = "",
    ) -> "VerificationResult":
        if not 0.0 < float(score) < 1.0:
            raise ValueError("PARTIAL требует балл строго между 0 и 1")
        return cls(
            status=STATUS_PARTIAL,
            score=float(score),
            checks=list(checks or []),
            diagnostics=dict(diagnostics or {}),
            reason=reason,
        )

    @classmethod
    def failed(
        cls,
        reason: str,
        checks: Optional[Iterable[Dict[str, Any]]] = None,
        diagnostics=None,
    ) -> "VerificationResult":
        return cls(
            status=STATUS_FAIL,
            score=0.0,
            checks=list(checks or []),
            diagnostics=dict(diagnostics or {}),
            reason=reason,
        )

    @classmethod
    def not_verified(cls, reason: str, diagnostics=None) -> "VerificationResult":
        return cls(
            status=STATUS_NOT_VERIFIED,
            score=0.0,
            diagnostics=dict(diagnostics or {}),
            reason=reason,
        )

    @classmethod
    def infra_error(cls, reason: str, diagnostics=None) -> "VerificationResult":
        return cls(
            status=STATUS_INFRA_ERROR,
            score=0.0,
            diagnostics=dict(diagnostics or {}),
            reason=reason,
        )

    # --- совместимость с текущим контрактом verify() ----------------------

    @property
    def is_correct(self) -> bool:
        return self.status == STATUS_PASS

    @property
    def is_rated(self) -> bool:
        return self.status not in UNRATED_STATUSES

    def to_verify_dict(self) -> Dict[str, Any]:
        """
        Словарь в формате, который уже понимает TestRunner:
        ``is_correct`` для обратной совместимости плюс ``status`` и ``score``.

        Поля исполнения (``execution_backend``, ``isolation_level``,
        ``unsafe_execution``) поднимаются на верхний уровень, чтобы TestRunner и
        Reporter видели их без разбора diagnostics.
        """
        details: Dict[str, Any] = {"status": self.status, "checks": self.checks}
        details.update(self.diagnostics)
        if self.reason:
            details["reason"] = self.reason
        # Провенанс поднимается на верхний уровень: TestRunner сохраняет его в
        # записи, Reporter считает покрытие и не смешивает версии.
        lifted = {
            key: self.diagnostics.get(key)
            for key in (
                "execution_backend",
                "isolation_level",
                "manifest_id",
                "manifest_case_id",
                "manifest_pairs",
                "generator_version",
            )
        }
        return {
            "is_correct": self.is_correct,
            "score": self.score,
            "status": self.status,
            "details": details,
            "unsafe_execution": bool(self.diagnostics.get("unsafe_execution", False)),
            **lifted,
        }

    def to_dict(self) -> Dict[str, Any]:
        return {
            "status": self.status,
            "score": self.score,
            "checks": self.checks,
            "diagnostics": self.diagnostics,
            "reason": self.reason,
        }
