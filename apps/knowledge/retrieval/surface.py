"""Safe, project-scoped WP-202 vector-search surface and governance trace.

The production runtime is deliberately unresolved in Action 9.  Tests and a
future reviewed factory inject the existing ``VectorRetrievalService`` and an
``ArtifactStorageAdapter`` explicitly.  This module never reads environment
values, credentials, provider endpoints, or raw provider responses.
"""

from __future__ import annotations

import copy
import hashlib
import re
import time
import unicodedata
from dataclasses import dataclass
from io import BytesIO
from typing import Annotated, Final, Literal

from django.utils import timezone
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError as PydanticValidationError,
    field_validator,
    model_validator,
)

from apps.ai_orchestration.context_models import RetrievalTrace
from apps.ai_orchestration.contracts import RetrievalTraceStatus, RunType
from apps.ai_orchestration.run_models import AIRunStage
from apps.ai_orchestration.state_machine import (
    acknowledge_stage_success,
    claim_stage,
    create_workflow_run,
    enqueue_run,
    fail_stage,
)
from apps.ai_orchestration.workflows.registry import (
    DeterministicStageResult,
    WorkflowDefinition,
    WorkflowRegistry,
    WorkflowStageDefinition,
)
from apps.core.identifiers import UUID7ValidationError, generate_uuid7, parse_uuid7
from apps.knowledge.artifacts import ArtifactStorageAdapter
from apps.knowledge.artifacts.manifest import ArtifactManifest, ArtifactType
from apps.knowledge.contracts import (
    ACLEffect,
    ACLMode,
    ArtifactKind,
    ArtifactStatus,
    Locator,
    RevisionStatus,
    canonical_json_bytes,
)
from apps.knowledge.knowledge_models import KnowledgeChunk
from apps.knowledge.model_support import validate_acl_snapshot
from apps.knowledge.retrieval.contracts import (
    ACLPrincipalType,
    MandatoryACLFilter,
    RetrievalStatus,
    compute_acl_principal_sha256,
)
from apps.knowledge.retrieval.filtered import RetrievalScope
from apps.knowledge.retrieval.vector import (
    MAX_VECTOR_RESULTS,
    AuthorizationDropCounts,
    RetrievalFailureCode,
    RetrievalTraceSummary,
    VectorCandidate,
    VectorCandidateBatch,
)


KNOWLEDGE_VECTOR_SEARCH_REQUEST_SCHEMA_VERSION: Final = (
    "knowledge-vector-search-request/1.0"
)
KNOWLEDGE_VECTOR_SEARCH_RESPONSE_SCHEMA_VERSION: Final = (
    "knowledge-vector-search-response/1.0"
)
KNOWLEDGE_VECTOR_SEARCH_QUERY_SCHEMA_VERSION: Final = (
    "knowledge-vector-search-query/1.0"
)
KNOWLEDGE_VECTOR_SEARCH_TRACE_SCHEMA_VERSION: Final = (
    "knowledge-vector-search-trace/1.0"
)
KNOWLEDGE_VECTOR_SEARCH_WORKFLOW_NAME: Final = "knowledge-vector-search-v1"
KNOWLEDGE_VECTOR_SEARCH_WORKFLOW_VERSION: Final = (
    "knowledge-vector-search-v1/1.0"
)
KNOWLEDGE_VECTOR_SEARCH_STAGE_KEY: Final = "vector_search"
MAX_QUERY_SCALARS: Final = 4_096
MAX_QUERY_BYTES: Final = 16_384
MAX_SNIPPET_SCALARS: Final = 512
MAX_QUERY_ARTIFACT_BYTES: Final = 64 * 1024
MAX_TRACE_ARTIFACT_BYTES: Final = 1024 * 1024
_SHA256_RE: Final = re.compile(r"^[0-9a-f]{64}$", re.ASCII)


class VectorSearchError(RuntimeError):
    """A fixed-code API-safe search failure."""

    __slots__ = ("code", "trace_uid")

    def __init__(self, code: str, *, trace_uid: str | None = None) -> None:
        allowed = {
            "knowledge_search_invalid",
            "knowledge_search_unavailable",
            "knowledge_search_authorization_changed",
        }
        self.code = code if code in allowed else "knowledge_search_unavailable"
        self.trace_uid = trace_uid
        super().__init__(self.code)


def _plain_string(value: object) -> str:
    if type(value) is not str:
        raise ValueError("A plain string is required.")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("String is not valid Unicode.") from None
    return value


def _query(value: object) -> str:
    exact = _plain_string(value)
    if (
        not exact.strip()
        or unicodedata.normalize("NFC", exact) != exact
        or len(exact) > MAX_QUERY_SCALARS
        or len(exact.encode("utf-8")) > MAX_QUERY_BYTES
        or "\x00" in exact
        or any(unicodedata.category(character) == "Cs" for character in exact)
    ):
        raise ValueError("Query is invalid.")
    return exact


def _uuid7_string(value: object) -> str:
    exact = _plain_string(value)
    try:
        parsed = str(parse_uuid7(exact))
    except (TypeError, UUID7ValidationError, ValueError):
        raise ValueError("Identifier is invalid.") from None
    if parsed != exact:
        raise ValueError("Identifier is invalid.")
    return exact


def _sha256(value: object) -> str:
    if type(value) is str and _SHA256_RE.fullmatch(value) is not None:
        return value
    raise ValueError("Digest is invalid.")


ExactString = Annotated[str, BeforeValidator(_plain_string)]
StrictSha256 = Annotated[str, BeforeValidator(_sha256)]


class _FrozenStrictContract(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        strict=True,
        validate_default=True,
        hide_input_in_errors=True,
    )


class KnowledgeVectorSearchRequest(_FrozenStrictContract):
    schema_version: Literal[KNOWLEDGE_VECTOR_SEARCH_REQUEST_SCHEMA_VERSION] = (
        KNOWLEDGE_VECTOR_SEARCH_REQUEST_SCHEMA_VERSION
    )
    project_uid: ExactString
    query: ExactString
    top_k: int = Field(default=MAX_VECTOR_RESULTS, strict=True, ge=1, le=MAX_VECTOR_RESULTS)
    source_uids: tuple[ExactString, ...] = ()
    artifact_kinds: tuple[ArtifactKind, ...] = ()
    include_derived: bool = Field(default=True, strict=True)

    @field_validator("project_uid", mode="before")
    @classmethod
    def validate_project_uid(cls, value: object) -> str:
        return _uuid7_string(value)

    @field_validator("query", mode="before")
    @classmethod
    def validate_query(cls, value: object) -> str:
        return _query(value)

    @field_validator("source_uids", mode="before")
    @classmethod
    def validate_source_uids(cls, value: object) -> tuple[str, ...]:
        if type(value) not in {list, tuple} or len(value) > 32:
            raise ValueError("Source filters are invalid.")
        parsed = tuple(_uuid7_string(item) for item in value)
        if len(parsed) != len(set(parsed)):
            raise ValueError("Source filters are invalid.")
        return tuple(sorted(parsed))

    @field_validator("artifact_kinds", mode="before")
    @classmethod
    def validate_artifact_kinds(
        cls,
        value: object,
    ) -> tuple[ArtifactKind, ...]:
        if type(value) not in {list, tuple}:
            raise ValueError("Artifact kind filters are invalid.")
        parsed = tuple(ArtifactKind.parse(item) for item in value)
        if len(parsed) != len(set(parsed)):
            raise ValueError("Artifact kind filters are invalid.")
        return tuple(sorted(parsed, key=lambda item: item.value))

    @classmethod
    def from_payload(cls, value: object) -> "KnowledgeVectorSearchRequest":
        if type(value) is not dict:
            raise VectorSearchError("knowledge_search_invalid")
        try:
            return cls.model_validate(value)
        except (PydanticValidationError, TypeError, ValueError):
            raise VectorSearchError("knowledge_search_invalid") from None

    def scope(self) -> RetrievalScope:
        return RetrievalScope(
            source_uids=self.source_uids,
            artifact_kinds=self.artifact_kinds,
            include_derived=self.include_derived,
        )


class KnowledgeVectorSearchCitation(_FrozenStrictContract):
    source_uid: ExactString
    locator: dict[str, object]

    @field_validator("source_uid", mode="before")
    @classmethod
    def validate_source_uid(cls, value: object) -> str:
        return _uuid7_string(value)

    @field_validator("locator", mode="before")
    @classmethod
    def validate_locator(cls, value: object) -> dict[str, object]:
        if type(value) is not dict:
            raise ValueError("Citation locator is invalid.")
        return Locator.model_validate(copy.deepcopy(value)).model_dump(mode="json")


class KnowledgeVectorSearchResult(_FrozenStrictContract):
    chunk_uid: StrictSha256
    artifact_uid: ExactString
    revision_uid: ExactString
    rank: int = Field(strict=True, ge=1, le=MAX_VECTOR_RESULTS)
    score: float = Field(strict=True, allow_inf_nan=False)
    title: ExactString
    structural_path: ExactString
    snippet: ExactString
    citation: KnowledgeVectorSearchCitation

    @field_validator("artifact_uid", "revision_uid", mode="before")
    @classmethod
    def validate_uuid7_fields(cls, value: object) -> str:
        return _uuid7_string(value)

    @field_validator("snippet")
    @classmethod
    def validate_snippet(cls, value: str) -> str:
        if len(value) > MAX_SNIPPET_SCALARS:
            raise ValueError("Snippet is too large.")
        return value


class KnowledgeVectorSearchResponse(_FrozenStrictContract):
    schema_version: Literal[KNOWLEDGE_VECTOR_SEARCH_RESPONSE_SCHEMA_VERSION] = (
        KNOWLEDGE_VECTOR_SEARCH_RESPONSE_SCHEMA_VERSION
    )
    run_uid: ExactString
    trace_uid: ExactString
    status: Literal["succeeded", "degraded"]
    degraded_codes: tuple[ExactString, ...]
    compatibility_hash: StrictSha256
    results: tuple[KnowledgeVectorSearchResult, ...]

    @field_validator("run_uid", "trace_uid", mode="before")
    @classmethod
    def validate_uuid7_fields(cls, value: object) -> str:
        return _uuid7_string(value)

    @model_validator(mode="after")
    def validate_response(self) -> "KnowledgeVectorSearchResponse":
        if (
            len(self.results) > MAX_VECTOR_RESULTS
            or tuple(item.rank for item in self.results)
            != tuple(range(1, len(self.results) + 1))
            or (self.status == "degraded") != bool(self.degraded_codes)
        ):
            raise ValueError("Search response is invalid.")
        return self


@dataclass(frozen=True, slots=True)
class VectorSearchRuntime:
    retrieval_service: object
    artifact_storage: ArtifactStorageAdapter
    storage_alias: str = "knowledge_parsed"
    database: str = "default"

    def __post_init__(self) -> None:
        compatibility = getattr(self.retrieval_service, "compatibility", None)
        if (
            not callable(getattr(self.retrieval_service, "retrieve", None))
            or not isinstance(self.artifact_storage, ArtifactStorageAdapter)
            or type(self.storage_alias) is not str
            or re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", self.storage_alias) is None
            or type(self.database) is not str
            or not self.database
            or compatibility is None
            or _SHA256_RE.fullmatch(
                str(getattr(compatibility, "compatibility_hash", ""))
            )
            is None
        ):
            raise VectorSearchError("knowledge_search_unavailable")

    @property
    def compatibility_hash(self) -> str:
        return self.retrieval_service.compatibility.compatibility_hash


def resolve_vector_search_runtime() -> VectorSearchRuntime | None:
    """Return no runtime until Action 10 installs reviewed provider wiring."""

    return None


def _workflow_registry() -> WorkflowRegistry:
    registry = WorkflowRegistry()
    registry.register(
        WorkflowDefinition(
            workflow_name=KNOWLEDGE_VECTOR_SEARCH_WORKFLOW_NAME,
            workflow_version=KNOWLEDGE_VECTOR_SEARCH_WORKFLOW_VERSION,
            run_type=RunType.QUERY_PLANNING,
            stages=(
                WorkflowStageDefinition(
                    stage_key=KNOWLEDGE_VECTOR_SEARCH_STAGE_KEY,
                    ordinal=1,
                    max_attempts=1,
                    output_schema_version=KNOWLEDGE_VECTOR_SEARCH_TRACE_SCHEMA_VERSION,
                    executor_id="deterministic",
                ),
            ),
        )
    )
    return registry


def _put_json_artifact(
    *,
    runtime: VectorSearchRuntime,
    project_uid: str,
    payload: dict[str, object],
    max_bytes: int,
) -> ArtifactManifest:
    try:
        content = canonical_json_bytes(payload, max_bytes=max_bytes)
        return runtime.artifact_storage.put(
            stream=BytesIO(content),
            project_uid=project_uid,
            artifact_type=ArtifactType.REPORT,
            artifact_uid=generate_uuid7(),
            created_at=timezone.now(),
            content_type="application/json",
            storage_alias=runtime.storage_alias,
            max_bytes=max_bytes,
        )
    except Exception:
        raise VectorSearchError("knowledge_search_unavailable") from None


def _request_principal_hashes(*, project_uid: str, user, role: str) -> tuple[str, ...]:
    try:
        identifiers: list[tuple[ACLPrincipalType, str]] = [
            (ACLPrincipalType.PROJECT, project_uid),
            (ACLPrincipalType.EVERYONE, "*"),
            (ACLPrincipalType.USER, str(user.pk)),
            (ACLPrincipalType.ROLE, role),
        ]
        group_ids = tuple(
            user.groups.order_by("pk").values_list("pk", flat=True)[:253]
        )
        if len(group_ids) > 252:
            raise ValueError
        identifiers.extend(
            (ACLPrincipalType.GROUP, str(group_id)) for group_id in group_ids
        )
        hashes = tuple(
            sorted(
                {
                    compute_acl_principal_sha256(
                        project_uid=project_uid,
                        principal_type=principal_type,
                        canonical_identifier=identifier,
                    )
                    for principal_type, identifier in identifiers
                }
            )
        )
        if len(hashes) > 256:
            raise ValueError
        return hashes
    except Exception:
        raise VectorSearchError("knowledge_search_unavailable") from None


def _filters_hash(
    mandatory_filter: MandatoryACLFilter,
    scope: RetrievalScope,
) -> str:
    return hashlib.sha256(
        canonical_json_bytes(
            {
                "schema_version": "knowledge-vector-search-filters/1.0",
                "mandatory_filter_sha256": mandatory_filter.filter_hash,
                "scope_sha256": scope.scope_hash,
            }
        )
    ).hexdigest()


def _candidate_score(candidate: VectorCandidate) -> float:
    return (
        candidate.rrf_score
        if candidate.reranker_score is None
        else candidate.reranker_score
    )


def _acl_allows(artifact, principals: frozenset[str]) -> bool:
    try:
        payload, digest, mode = validate_acl_snapshot(copy.deepcopy(artifact.acl_snapshot))
    except Exception:
        return False
    if artifact.acl_mode != mode or artifact.acl_hash != digest:
        return False
    if mode == ACLMode.PROJECT.value:
        return True
    deny = {
        item["principal_sha256"]
        for item in payload["entries"]
        if item["effect"] == ACLEffect.DENY.value
    }
    allow = {
        item["principal_sha256"]
        for item in payload["entries"]
        if item["effect"] == ACLEffect.ALLOW.value
    }
    return not principals.intersection(deny) and bool(principals.intersection(allow))


def _hydrate_authoritative_results(
    *,
    batch: VectorCandidateBatch,
    request: KnowledgeVectorSearchRequest,
    principal_hashes: tuple[str, ...],
    database: str,
) -> tuple[KnowledgeVectorSearchResult, ...]:
    candidates = batch.candidates
    rows = (
        KnowledgeChunk.objects.using(database)
        .select_related(
            "project",
            "revision__project",
            "revision__artifact__project",
            "revision__artifact__source__project",
        )
        .filter(uid__in=tuple(item.chunk_uid for item in candidates))
    )
    chunks = {item.uid: item for item in rows}
    requested_sources = set(request.source_uids)
    requested_kinds = {item.value for item in request.artifact_kinds}
    principals = frozenset(principal_hashes)
    results: list[KnowledgeVectorSearchResult] = []
    for candidate in candidates:
        chunk = chunks.get(candidate.chunk_uid)
        if chunk is None:
            raise VectorSearchError("knowledge_search_authorization_changed")
        revision = chunk.revision
        artifact = revision.artifact
        source = artifact.source
        if (
            str(chunk.project.uid) != request.project_uid
            or str(revision.project.uid) != request.project_uid
            or str(artifact.project.uid) != request.project_uid
            or str(source.project.uid) != request.project_uid
            or chunk.revision_id != revision.uid
            or revision.artifact_id != artifact.uid
            or artifact.source_id != source.uid
            or candidate.project_uid != request.project_uid
            or candidate.source_uid != str(source.uid)
            or candidate.artifact_uid != str(artifact.uid)
            or candidate.revision_uid != str(revision.uid)
            or candidate.search_text_sha256 != chunk.search_text_hash
            or artifact.status != ArtifactStatus.ACTIVE.value
            or artifact.current_revision_id != revision.uid
            or revision.status != RevisionStatus.READY.value
            or (requested_sources and str(source.uid) not in requested_sources)
            or (requested_kinds and artifact.artifact_kind not in requested_kinds)
            or (not request.include_derived and chunk.derived)
            or not _acl_allows(artifact, principals)
        ):
            raise VectorSearchError("knowledge_search_authorization_changed")
        results.append(
            KnowledgeVectorSearchResult(
                chunk_uid=chunk.uid,
                artifact_uid=str(artifact.uid),
                revision_uid=str(revision.uid),
                rank=candidate.rank,
                score=_candidate_score(candidate),
                title=artifact.title,
                structural_path=chunk.structural_path,
                snippet=chunk.text[:MAX_SNIPPET_SCALARS],
                citation=KnowledgeVectorSearchCitation(
                    source_uid=str(source.uid),
                    locator=copy.deepcopy(chunk.locator),
                ),
            )
        )
    return tuple(results)


def _trace_payload(
    batch: VectorCandidateBatch,
    *,
    status_value: str,
) -> dict[str, object]:
    return {
        "schema_version": KNOWLEDGE_VECTOR_SEARCH_TRACE_SCHEMA_VERSION,
        "candidate_batch_schema_version": batch.schema_version,
        "compatibility_hash": batch.compatibility_hash,
        "filter_hash": batch.filter_hash,
        "query_sha256": batch.query_sha256,
        "status": status_value,
        "degraded_codes": [item.value for item in batch.degraded_codes],
        "candidate_count": batch.trace.fused_count,
        "selected_count": 0 if status_value == "failed" else len(batch.candidates),
        "candidates": [
            {
                "artifact_uid": item.artifact_uid,
                "revision_uid": item.revision_uid,
                "chunk_uid": item.chunk_uid,
                "rank": item.rank,
                # Canonical governed JSON forbids binary floats; preserve the
                # finite score deterministically as an exact decimal string.
                "score": format(_candidate_score(item), ".17g"),
                "candidate_schema_version": batch.schema_version,
            }
            for item in batch.candidates
        ],
    }


def _unavailable_batch(
    *,
    project_uid: str,
    compatibility_hash: str,
    filter_hash: str,
    query: str,
) -> VectorCandidateBatch:
    return VectorCandidateBatch(
        project_uid=project_uid,
        status=RetrievalStatus.FAILED,
        degraded_codes=(),
        failure_code=RetrievalFailureCode.RETRIEVAL_UNAVAILABLE,
        compatibility_hash=compatibility_hash,
        filter_hash=filter_hash,
        query_sha256=hashlib.sha256(query.encode("utf-8")).hexdigest(),
        candidates=(),
        trace=RetrievalTraceSummary(
            dense_candidate_count=0,
            lexical_candidate_count=0,
            dense_eligible_count=0,
            lexical_eligible_count=0,
            dense_authorized_count=0,
            lexical_authorized_count=0,
            dense_overflow_count=0,
            lexical_overflow_count=0,
            fused_count=0,
            reranker_input_count=0,
            selected_count=0,
            dense_qdrant_called=False,
            lexical_qdrant_called=False,
            reranker_called=False,
            authorization_completed=False,
            dense_latency_ms=0,
            lexical_latency_ms=0,
            reranker_latency_ms=0,
            authorization_drops=AuthorizationDropCounts(),
        ),
    )


def _persist_trace(
    *,
    runtime: VectorSearchRuntime,
    run,
    stage,
    query_manifest: ArtifactManifest,
    batch: VectorCandidateBatch,
    filters_hash: str,
    latency_ms: int,
    status_value: str,
) -> tuple[RetrievalTrace, ArtifactManifest]:
    trace_manifest = _put_json_artifact(
        runtime=runtime,
        project_uid=str(run.project.uid),
        payload=_trace_payload(batch, status_value=status_value),
        max_bytes=MAX_TRACE_ARTIFACT_BYTES,
    )
    degraded_reason = (
        batch.degraded_codes[0].value
        if status_value == RetrievalTraceStatus.DEGRADED.value
        and batch.degraded_codes
        else None
    )
    try:
        trace = RetrievalTrace.objects.using(runtime.database).create(
            run=run,
            stage=stage,
            query_artifact=query_manifest.model_dump(mode="json"),
            query_hash=query_manifest.sha256,
            filters_hash=filters_hash,
            trace_artifact=trace_manifest.model_dump(mode="json"),
            trace_hash=trace_manifest.sha256,
            candidate_count=batch.trace.fused_count,
            selected_count=(0 if status_value == "failed" else len(batch.candidates)),
            latency_ms=max(0, latency_ms),
            status=status_value,
            degraded_reason_code=degraded_reason,
        )
    except Exception:
        raise VectorSearchError("knowledge_search_unavailable") from None
    return trace, trace_manifest


def _failure_digest(code: str) -> str:
    return hashlib.sha256(
        canonical_json_bytes(
            {
                "schema_version": "knowledge-vector-search-error/1.0",
                "code": code,
            }
        )
    ).hexdigest()


def _fail_claim_safely(*, registry, claim, database: str, code: str) -> None:
    try:
        fail_stage(
            registry=registry,
            run_uid=claim.run_uid,
            stage_uid=claim.stage_uid,
            expected_run_version=claim.run_version,
            expected_stage_version=claim.stage_version,
            worker_id=claim.lease_owner,
            lease_token=claim.lease_token,
            error_digest=_failure_digest(code),
            using=database,
        )
    except Exception:
        pass


def execute_vector_search(
    *,
    runtime: VectorSearchRuntime,
    search_request: KnowledgeVectorSearchRequest,
    project,
    user,
    role: str,
) -> KnowledgeVectorSearchResponse:
    """Run one deterministic, zero-LLM vector search with artifact-backed trace."""

    if (
        type(runtime) is not VectorSearchRuntime
        or type(search_request) is not KnowledgeVectorSearchRequest
        or str(getattr(project, "uid", "")) != search_request.project_uid
        or type(role) is not str
        or not role
    ):
        raise VectorSearchError("knowledge_search_invalid")

    query_manifest = _put_json_artifact(
        runtime=runtime,
        project_uid=search_request.project_uid,
        payload={
            "schema_version": KNOWLEDGE_VECTOR_SEARCH_QUERY_SCHEMA_VERSION,
            "query": search_request.query,
        },
        max_bytes=MAX_QUERY_ARTIFACT_BYTES,
    )
    registry = _workflow_registry()
    try:
        creation = create_workflow_run(
            registry=registry,
            project=project,
            # Existing AIRun v1 intentionally has no stable User UUIDv7 actor
            # identity; request authorization remains enforced by this surface.
            actor=None,
            run_type=RunType.QUERY_PLANNING,
            workflow_name=KNOWLEDGE_VECTOR_SEARCH_WORKFLOW_NAME,
            workflow_version=KNOWLEDGE_VECTOR_SEARCH_WORKFLOW_VERSION,
            objective="Execute one authorized knowledge vector search.",
            input_artifact=query_manifest.model_dump(mode="json"),
            client_idempotency_key=str(generate_uuid7()),
            using=runtime.database,
        )
        run = enqueue_run(
            registry=registry,
            run_uid=creation.run.uid,
            expected_run_version=creation.run.version,
            using=runtime.database,
        )
        stage = AIRunStage.objects.using(runtime.database).get(
            run=run,
            stage_key=KNOWLEDGE_VECTOR_SEARCH_STAGE_KEY,
        )
        claim = claim_stage(
            registry=registry,
            run_uid=run.uid,
            stage_uid=stage.uid,
            expected_run_version=run.version,
            expected_stage_version=stage.version,
            worker_id=f"knowledge-vector-search-{generate_uuid7()}",
            using=runtime.database,
        )
    except Exception:
        raise VectorSearchError("knowledge_search_unavailable") from None

    filters_hash = hashlib.sha256(
        b"knowledge-vector-search-filters-unavailable/1.0"
    ).hexdigest()
    latency_ms = 0
    try:
        principal_hashes = _request_principal_hashes(
            project_uid=search_request.project_uid,
            user=user,
            role=role,
        )
        mandatory_filter = MandatoryACLFilter(
            collection_compatibility_hash=runtime.compatibility_hash,
            project_uid=search_request.project_uid,
            request_principal_hashes=principal_hashes,
        )
        scope = search_request.scope()
        filters_hash = _filters_hash(mandatory_filter, scope)
        started = time.monotonic_ns()
        batch = runtime.retrieval_service.retrieve(
            query=search_request.query,
            mandatory_filter=mandatory_filter,
            scope=scope,
            top_k=search_request.top_k,
        )
        latency_ms = max(0, (time.monotonic_ns() - started) // 1_000_000)
        if type(batch) is not VectorCandidateBatch:
            raise VectorSearchError("knowledge_search_unavailable")
    except Exception as failure:
        code = (
            failure.code
            if isinstance(failure, VectorSearchError)
            else "knowledge_search_unavailable"
        )
        trace_uid = None
        try:
            failed_batch = _unavailable_batch(
                project_uid=search_request.project_uid,
                compatibility_hash=runtime.compatibility_hash,
                filter_hash=filters_hash,
                query=search_request.query,
            )
            trace, _trace_manifest = _persist_trace(
                runtime=runtime,
                run=creation.run,
                stage=stage,
                query_manifest=query_manifest,
                batch=failed_batch,
                filters_hash=filters_hash,
                latency_ms=latency_ms,
                status_value=RetrievalTraceStatus.FAILED.value,
            )
            trace_uid = str(trace.uid)
        except Exception:
            pass
        finally:
            _fail_claim_safely(
                registry=registry,
                claim=claim,
                database=runtime.database,
                code=code,
            )
        raise VectorSearchError(code, trace_uid=trace_uid) from None

    if batch.status is RetrievalStatus.FAILED:
        trace_uid = None
        try:
            trace, _trace_manifest = _persist_trace(
                runtime=runtime,
                run=creation.run,
                stage=stage,
                query_manifest=query_manifest,
                batch=batch,
                filters_hash=filters_hash,
                latency_ms=latency_ms,
                status_value=RetrievalTraceStatus.FAILED.value,
            )
            trace_uid = str(trace.uid)
        finally:
            _fail_claim_safely(
                registry=registry,
                claim=claim,
                database=runtime.database,
                code="knowledge_search_unavailable",
            )
        raise VectorSearchError(
            "knowledge_search_unavailable",
            trace_uid=trace_uid,
        )

    try:
        results = _hydrate_authoritative_results(
            batch=batch,
            request=search_request,
            principal_hashes=principal_hashes,
            database=runtime.database,
        )
    except VectorSearchError as exc:
        trace_uid = None
        try:
            trace, _trace_manifest = _persist_trace(
                runtime=runtime,
                run=creation.run,
                stage=stage,
                query_manifest=query_manifest,
                batch=batch,
                filters_hash=filters_hash,
                latency_ms=latency_ms,
                status_value=RetrievalTraceStatus.FAILED.value,
            )
            trace_uid = str(trace.uid)
        finally:
            _fail_claim_safely(
                registry=registry,
                claim=claim,
                database=runtime.database,
                code=exc.code,
            )
        raise VectorSearchError(exc.code, trace_uid=trace_uid) from None

    status_value = batch.status.value
    try:
        trace, trace_manifest = _persist_trace(
            runtime=runtime,
            run=creation.run,
            stage=stage,
            query_manifest=query_manifest,
            batch=batch,
            filters_hash=filters_hash,
            latency_ms=latency_ms,
            status_value=status_value,
        )
        acknowledge_stage_success(
            registry=registry,
            run_uid=claim.run_uid,
            stage_uid=claim.stage_uid,
            expected_run_version=claim.run_version,
            expected_stage_version=claim.stage_version,
            worker_id=claim.lease_owner,
            lease_token=claim.lease_token,
            result=DeterministicStageResult(
                output_schema_version=KNOWLEDGE_VECTOR_SEARCH_TRACE_SCHEMA_VERSION,
                output_artifact=trace_manifest.model_dump(mode="json"),
            ),
            using=runtime.database,
        )
    except VectorSearchError:
        _fail_claim_safely(
            registry=registry,
            claim=claim,
            database=runtime.database,
            code="knowledge_search_unavailable",
        )
        raise
    except Exception:
        _fail_claim_safely(
            registry=registry,
            claim=claim,
            database=runtime.database,
            code="knowledge_search_unavailable",
        )
        raise VectorSearchError("knowledge_search_unavailable") from None

    return KnowledgeVectorSearchResponse(
        run_uid=str(creation.run.uid),
        trace_uid=str(trace.uid),
        status=status_value,
        degraded_codes=tuple(item.value for item in batch.degraded_codes),
        compatibility_hash=batch.compatibility_hash,
        results=results,
    )


__all__ = [
    "KNOWLEDGE_VECTOR_SEARCH_QUERY_SCHEMA_VERSION",
    "KNOWLEDGE_VECTOR_SEARCH_REQUEST_SCHEMA_VERSION",
    "KNOWLEDGE_VECTOR_SEARCH_RESPONSE_SCHEMA_VERSION",
    "KNOWLEDGE_VECTOR_SEARCH_STAGE_KEY",
    "KNOWLEDGE_VECTOR_SEARCH_TRACE_SCHEMA_VERSION",
    "KNOWLEDGE_VECTOR_SEARCH_WORKFLOW_NAME",
    "KNOWLEDGE_VECTOR_SEARCH_WORKFLOW_VERSION",
    "KnowledgeVectorSearchRequest",
    "KnowledgeVectorSearchResponse",
    "KnowledgeVectorSearchResult",
    "VectorSearchError",
    "VectorSearchRuntime",
    "execute_vector_search",
    "resolve_vector_search_runtime",
]
