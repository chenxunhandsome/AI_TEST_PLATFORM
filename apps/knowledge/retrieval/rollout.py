"""Dry-run-first WP-202 vector rollout and rollback control plane.

The module contains no Qdrant SDK, environment, credential, filesystem, or
network access.  Apply operations require an explicitly injected port.  The
default management-command resolver intentionally returns no port until the
Action 10 capability/rollout gate supplies a reviewed production factory.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Final, Protocol, runtime_checkable

from apps.knowledge.retrieval.contracts import parse_physical_collection_name
from backend.feature_flags import configured_qdrant_retrieval_v2


SHA256_PATTERN: Final = re.compile(r"^[0-9a-f]{64}$", re.ASCII)
SAFE_AUDIT_PATTERN: Final = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$",
    re.ASCII,
)
ROLLOUT_PLAN_SCHEMA_VERSION: Final = "knowledge-vector-rollout-plan/1.0"
ROLLOUT_EVIDENCE_SCHEMA_VERSION: Final = "knowledge-vector-rollout-evidence/1.0"


class VectorRolloutOperation(str, Enum):
    BACKFILL = "backfill"
    SHADOW = "shadow"
    CUTOVER = "cutover"
    ROLLBACK = "rollback"
    RETIRE = "retire"

    @classmethod
    def parse(cls, value: object) -> "VectorRolloutOperation":
        if isinstance(value, cls):
            return value
        if type(value) is str:
            try:
                return cls(value)
            except ValueError:
                pass
        raise VectorRolloutError("operation_invalid")


class VectorRolloutError(RuntimeError):
    """A fixed-code rollout rejection with no provider or input echo."""

    __slots__ = ("code",)

    def __init__(self, code: str) -> None:
        allowed = {
            "operation_invalid",
            "request_invalid",
            "apply_requires_safe_actor_and_reason",
            "apply_requires_expected_state",
            "rollout_runtime_unavailable",
            "rollout_evidence_invalid",
            "compatibility_hash_mismatch",
            "alias_target_changed",
            "idf_snapshot_unverified",
            "projection_latches_must_be_disabled",
            "projection_handlers_in_flight",
            "projection_drift_present",
            "golden_or_shadow_gate_failed",
            "retention_window_not_elapsed",
            "rollback_rehearsal_required",
            "collection_is_alias_target",
            "rollout_apply_failed",
        }
        self.code = code if code in allowed else "rollout_apply_failed"
        super().__init__(self.code)


def _sha256(value: object) -> str:
    if type(value) is str and SHA256_PATTERN.fullmatch(value) is not None:
        return value
    raise VectorRolloutError("request_invalid")


def _physical_name(value: object) -> str:
    try:
        parse_physical_collection_name(value)
    except Exception:
        raise VectorRolloutError("request_invalid") from None
    return value  # type: ignore[return-value]


def _alias_target(value: object) -> str | None:
    if value is None or value == "absent":
        return None
    return _physical_name(value)


def _safe_audit(value: object) -> str:
    if type(value) is str and SAFE_AUDIT_PATTERN.fullmatch(value) is not None:
        return value
    raise VectorRolloutError("apply_requires_safe_actor_and_reason")


def _non_negative_integer(value: object) -> int:
    if type(value) is not int or value < 0:
        raise VectorRolloutError("rollout_evidence_invalid")
    return value


@dataclass(frozen=True, slots=True)
class VectorRolloutRequest:
    operation: VectorRolloutOperation
    target_collection: str
    expected_compatibility_hash: str
    expected_alias_target: str | None
    apply: bool = False
    actor: str | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "operation", VectorRolloutOperation.parse(self.operation))
        object.__setattr__(self, "target_collection", _physical_name(self.target_collection))
        object.__setattr__(
            self,
            "expected_compatibility_hash",
            _sha256(self.expected_compatibility_hash),
        )
        target_compatibility, _target_build = parse_physical_collection_name(
            self.target_collection
        )
        if target_compatibility != self.expected_compatibility_hash:
            raise VectorRolloutError("compatibility_hash_mismatch")
        object.__setattr__(
            self,
            "expected_alias_target",
            _alias_target(self.expected_alias_target),
        )
        if type(self.apply) is not bool:
            raise VectorRolloutError("request_invalid")
        if self.apply:
            object.__setattr__(self, "actor", _safe_audit(self.actor))
            object.__setattr__(self, "reason", _safe_audit(self.reason))
        elif self.actor is not None or self.reason is not None:
            raise VectorRolloutError("request_invalid")


@dataclass(frozen=True, slots=True)
class VectorRolloutEvidence:
    compatibility_hash: str
    target_collection: str
    observed_alias_target: str | None
    idf_snapshot_verified: bool
    high_water_sha256: str
    eligible_count: int
    written_count: int
    missing_count: int
    mismatch_count: int
    staged_count: int
    in_flight_count: int
    golden_passed: bool
    shadow_passed: bool
    retained_days: int = 0
    rehearsal_count: int = 0
    alias_targets: tuple[str, ...] = ()
    schema_version: str = ROLLOUT_EVIDENCE_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.schema_version != ROLLOUT_EVIDENCE_SCHEMA_VERSION:
            raise VectorRolloutError("rollout_evidence_invalid")
        object.__setattr__(self, "compatibility_hash", _sha256(self.compatibility_hash))
        object.__setattr__(self, "target_collection", _physical_name(self.target_collection))
        object.__setattr__(
            self,
            "observed_alias_target",
            _alias_target(self.observed_alias_target),
        )
        object.__setattr__(self, "high_water_sha256", _sha256(self.high_water_sha256))
        for field_name in (
            "eligible_count",
            "written_count",
            "missing_count",
            "mismatch_count",
            "staged_count",
            "in_flight_count",
            "retained_days",
            "rehearsal_count",
        ):
            object.__setattr__(
                self,
                field_name,
                _non_negative_integer(getattr(self, field_name)),
            )
        for field_name in (
            "idf_snapshot_verified",
            "golden_passed",
            "shadow_passed",
        ):
            if type(getattr(self, field_name)) is not bool:
                raise VectorRolloutError("rollout_evidence_invalid")
        if type(self.alias_targets) is not tuple:
            raise VectorRolloutError("rollout_evidence_invalid")
        aliases = tuple(_physical_name(item) for item in self.alias_targets)
        if aliases != tuple(sorted(set(aliases))):
            raise VectorRolloutError("rollout_evidence_invalid")
        object.__setattr__(self, "alias_targets", aliases)
        if (
            self.written_count > self.eligible_count
            or self.missing_count > self.eligible_count
            or self.mismatch_count > self.eligible_count
            or self.staged_count > self.eligible_count
        ):
            raise VectorRolloutError("rollout_evidence_invalid")


@dataclass(frozen=True, slots=True)
class VectorRolloutResult:
    operation: VectorRolloutOperation
    applied: bool
    target_collection: str
    compatibility_hash: str
    alias_mutations: int
    schema_version: str = ROLLOUT_PLAN_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if (
            self.schema_version != ROLLOUT_PLAN_SCHEMA_VERSION
            or type(self.applied) is not bool
            or type(self.alias_mutations) is not int
            or self.alias_mutations not in {0, 1}
        ):
            raise VectorRolloutError("rollout_evidence_invalid")


@runtime_checkable
class VectorRolloutPort(Protocol):
    """The minimum reviewed apply surface; implementations own external I/O."""

    def inspect(self, request: VectorRolloutRequest) -> VectorRolloutEvidence: ...

    def apply_non_alias(
        self,
        request: VectorRolloutRequest,
        evidence: VectorRolloutEvidence,
    ) -> None: ...

    def switch_alias(
        self,
        *,
        expected_target: str | None,
        new_target: str,
        actor: str,
        reason: str,
    ) -> None: ...

    def retire_collection(
        self,
        *,
        target: str,
        actor: str,
        reason: str,
    ) -> None: ...


class DeterministicFakeVectorRolloutPort:
    """Network-free apply seam that records only closed operation metadata."""

    def __init__(self, evidence: VectorRolloutEvidence) -> None:
        if type(evidence) is not VectorRolloutEvidence:
            raise VectorRolloutError("rollout_evidence_invalid")
        self.evidence = evidence
        self.calls: list[tuple[str, str, str]] = []

    def inspect(self, request: VectorRolloutRequest) -> VectorRolloutEvidence:
        self.calls.append(("inspect", request.operation.value, request.target_collection))
        return self.evidence

    def apply_non_alias(
        self,
        request: VectorRolloutRequest,
        evidence: VectorRolloutEvidence,
    ) -> None:
        self.calls.append(("apply", request.operation.value, evidence.target_collection))

    def switch_alias(
        self,
        *,
        expected_target: str | None,
        new_target: str,
        actor: str,
        reason: str,
    ) -> None:
        self.calls.append(("switch_alias", expected_target or "absent", new_target))

    def retire_collection(
        self,
        *,
        target: str,
        actor: str,
        reason: str,
    ) -> None:
        self.calls.append(("retire", target, reason))


class VectorRolloutController:
    def __init__(
        self,
        *,
        latch_reader: Callable[[], tuple[bool, bool]] = configured_qdrant_retrieval_v2,
    ) -> None:
        if not callable(latch_reader):
            raise VectorRolloutError("request_invalid")
        self._latch_reader = latch_reader

    def execute(
        self,
        request: VectorRolloutRequest,
        *,
        port: VectorRolloutPort | None = None,
    ) -> VectorRolloutResult:
        if type(request) is not VectorRolloutRequest:
            raise VectorRolloutError("request_invalid")
        if not request.apply:
            return VectorRolloutResult(
                operation=request.operation,
                applied=False,
                target_collection=request.target_collection,
                compatibility_hash=request.expected_compatibility_hash,
                alias_mutations=0,
            )
        if port is None or not isinstance(port, VectorRolloutPort):
            raise VectorRolloutError("rollout_runtime_unavailable")
        try:
            evidence = port.inspect(request)
        except VectorRolloutError:
            raise
        except Exception:
            raise VectorRolloutError("rollout_apply_failed") from None
        self._validate_evidence(request, evidence)
        try:
            alias_mutations = self._apply(request, evidence, port)
        except VectorRolloutError:
            raise
        except Exception:
            raise VectorRolloutError("rollout_apply_failed") from None
        return VectorRolloutResult(
            operation=request.operation,
            applied=True,
            target_collection=request.target_collection,
            compatibility_hash=request.expected_compatibility_hash,
            alias_mutations=alias_mutations,
        )

    def _validate_evidence(
        self,
        request: VectorRolloutRequest,
        evidence: VectorRolloutEvidence,
    ) -> None:
        if type(evidence) is not VectorRolloutEvidence:
            raise VectorRolloutError("rollout_evidence_invalid")
        if (
            evidence.compatibility_hash != request.expected_compatibility_hash
            or evidence.target_collection != request.target_collection
        ):
            raise VectorRolloutError("compatibility_hash_mismatch")
        if evidence.observed_alias_target != request.expected_alias_target:
            raise VectorRolloutError("alias_target_changed")
        if not evidence.idf_snapshot_verified:
            raise VectorRolloutError("idf_snapshot_unverified")

        if request.operation in {
            VectorRolloutOperation.SHADOW,
            VectorRolloutOperation.CUTOVER,
            VectorRolloutOperation.ROLLBACK,
        } and (evidence.missing_count or evidence.mismatch_count or evidence.staged_count):
            raise VectorRolloutError("projection_drift_present")

        if request.operation in {
            VectorRolloutOperation.CUTOVER,
            VectorRolloutOperation.ROLLBACK,
        }:
            try:
                write_enabled, read_enabled = self._latch_reader()
            except Exception:
                raise VectorRolloutError("projection_latches_must_be_disabled") from None
            if write_enabled or read_enabled:
                raise VectorRolloutError("projection_latches_must_be_disabled")
            if evidence.in_flight_count:
                raise VectorRolloutError("projection_handlers_in_flight")
            if not evidence.golden_passed or not evidence.shadow_passed:
                raise VectorRolloutError("golden_or_shadow_gate_failed")

        if request.operation is VectorRolloutOperation.RETIRE:
            if evidence.retained_days < 7:
                raise VectorRolloutError("retention_window_not_elapsed")
            if evidence.rehearsal_count < 1:
                raise VectorRolloutError("rollback_rehearsal_required")
            if request.target_collection in evidence.alias_targets:
                raise VectorRolloutError("collection_is_alias_target")

    @staticmethod
    def _apply(
        request: VectorRolloutRequest,
        evidence: VectorRolloutEvidence,
        port: VectorRolloutPort,
    ) -> int:
        assert request.actor is not None and request.reason is not None
        if request.operation in {
            VectorRolloutOperation.BACKFILL,
            VectorRolloutOperation.SHADOW,
        }:
            port.apply_non_alias(request, evidence)
            return 0
        if request.operation in {
            VectorRolloutOperation.CUTOVER,
            VectorRolloutOperation.ROLLBACK,
        }:
            port.switch_alias(
                expected_target=request.expected_alias_target,
                new_target=request.target_collection,
                actor=request.actor,
                reason=request.reason,
            )
            return 1
        if request.operation is VectorRolloutOperation.RETIRE:
            port.retire_collection(
                target=request.target_collection,
                actor=request.actor,
                reason=request.reason,
            )
            return 0
        raise VectorRolloutError("operation_invalid")


def resolve_vector_rollout_port() -> VectorRolloutPort | None:
    """Return no production port until Action 10 installs reviewed wiring."""

    return None


__all__ = [
    "DeterministicFakeVectorRolloutPort",
    "ROLLOUT_EVIDENCE_SCHEMA_VERSION",
    "ROLLOUT_PLAN_SCHEMA_VERSION",
    "VectorRolloutController",
    "VectorRolloutError",
    "VectorRolloutEvidence",
    "VectorRolloutOperation",
    "VectorRolloutPort",
    "VectorRolloutRequest",
    "VectorRolloutResult",
    "resolve_vector_rollout_port",
]
