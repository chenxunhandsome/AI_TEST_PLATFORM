"""Pure deterministic application-side reciprocal-rank fusion."""

from __future__ import annotations

import math
import re
from typing import Annotated, Final, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)


RRF_K: Final = 60
RRF_MODALITY_WEIGHT: Final = 1.0
MAX_AUTHORIZED_MODALITY_CANDIDATES: Final = 60
SHA256_PATTERN: Final = r"^[0-9a-f]{64}$"
_SHA256_RE: Final = re.compile(SHA256_PATTERN, re.ASCII)


class RRFContractError(ValueError):
    """Input-free public failure for deterministic RRF."""


def _validated_sha256(value: object) -> str:
    if type(value) is str and _SHA256_RE.fullmatch(value) is not None:
        return value
    raise RRFContractError("Chunk UID is invalid.")


def _validated_finite_score(value: object) -> float:
    if type(value) not in {int, float}:
        raise RRFContractError("Candidate score must be a finite number.")
    converted = float(value)
    if not math.isfinite(converted):
        raise RRFContractError("Candidate score must be a finite number.")
    return converted


def _require_exact_integer(value: object) -> int:
    if type(value) is not int:
        raise RRFContractError("Rank must be a plain integer.")
    return value


StrictChunkUID = Annotated[
    str,
    StringConstraints(strict=True, pattern=SHA256_PATTERN),
    BeforeValidator(_validated_sha256),
]
StrictFiniteScore = Annotated[
    float,
    Field(strict=True, allow_inf_nan=False),
    BeforeValidator(_validated_finite_score),
]
StrictRank = Annotated[
    int,
    Field(strict=True, ge=1, le=MAX_AUTHORIZED_MODALITY_CANDIDATES),
    BeforeValidator(_require_exact_integer),
]


class _FrozenStrictContract(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        validate_default=True,
        hide_input_in_errors=True,
    )


class AuthorizedModalityCandidate(_FrozenStrictContract):
    """One MySQL-authorized candidate in canonical modality score order."""

    chunk_uid: StrictChunkUID
    score: StrictFiniteScore


class RRFCandidate(_FrozenStrictContract):
    chunk_uid: StrictChunkUID
    dense_rank: StrictRank | None
    lexical_rank: StrictRank | None
    rrf_score: StrictFiniteScore
    best_modality_rank: StrictRank

    @model_validator(mode="after")
    def validate_ranks_and_score(self) -> Self:
        ranks = tuple(
            rank for rank in (self.dense_rank, self.lexical_rank) if rank is not None
        )
        if not ranks or self.best_modality_rank != min(ranks):
            raise RRFContractError("RRF modality ranks are invalid.")
        expected = math.fsum(
            RRF_MODALITY_WEIGHT / (RRF_K + rank) for rank in ranks
        )
        if self.rrf_score != expected:
            raise RRFContractError("RRF score does not match modality ranks.")
        return self


def _validated_modality_candidates(
    value: object,
    *,
    modality_name: str,
) -> tuple[AuthorizedModalityCandidate, ...]:
    if (
        type(value) is not tuple
        or len(value) > MAX_AUTHORIZED_MODALITY_CANDIDATES
        or any(type(item) is not AuthorizedModalityCandidate for item in value)
    ):
        raise RRFContractError(f"{modality_name} candidates are invalid.")
    chunk_uids = tuple(item.chunk_uid for item in value)
    if len(chunk_uids) != len(set(chunk_uids)):
        raise RRFContractError(f"{modality_name} candidates contain a duplicate.")
    canonical = tuple(sorted(value, key=lambda item: (-item.score, item.chunk_uid)))
    if value != canonical:
        raise RRFContractError(
            f"{modality_name} candidates are not in canonical score order."
        )
    return value


def reciprocal_rank_fusion(
    *,
    dense_candidates: object,
    lexical_candidates: object,
) -> tuple[RRFCandidate, ...]:
    """Fuse authorized per-modality ranks with fixed k=60 and tie-breaks."""

    dense = _validated_modality_candidates(
        dense_candidates,
        modality_name="Dense",
    )
    lexical = _validated_modality_candidates(
        lexical_candidates,
        modality_name="Lexical",
    )
    dense_ranks = {
        candidate.chunk_uid: rank for rank, candidate in enumerate(dense, start=1)
    }
    lexical_ranks = {
        candidate.chunk_uid: rank for rank, candidate in enumerate(lexical, start=1)
    }

    fused: list[RRFCandidate] = []
    for chunk_uid in sorted(set(dense_ranks).union(lexical_ranks)):
        dense_rank = dense_ranks.get(chunk_uid)
        lexical_rank = lexical_ranks.get(chunk_uid)
        ranks = tuple(
            rank for rank in (dense_rank, lexical_rank) if rank is not None
        )
        score = math.fsum(
            RRF_MODALITY_WEIGHT / (RRF_K + rank) for rank in ranks
        )
        fused.append(
            RRFCandidate(
                chunk_uid=chunk_uid,
                dense_rank=dense_rank,
                lexical_rank=lexical_rank,
                rrf_score=score,
                best_modality_rank=min(ranks),
            )
        )

    return tuple(
        sorted(
            fused,
            key=lambda item: (
                -item.rrf_score,
                item.best_modality_rank,
                item.chunk_uid,
            ),
        )
    )


__all__ = [
    "AuthorizedModalityCandidate",
    "MAX_AUTHORIZED_MODALITY_CANDIDATES",
    "RRFCandidate",
    "RRFContractError",
    "RRF_K",
    "RRF_MODALITY_WEIGHT",
    "reciprocal_rank_fusion",
]
