"""Recoverable production ingestion Worker orchestration for WP-201.

The Celery message boundary carries only a Job UID, expected version, and safe
worker identifier.  Capability construction is explicit and happens after a
database claim; parser bytes, manifests, lease tokens, and exception details
never enter task arguments or results.
"""

from __future__ import annotations

import copy
import io
import re
import uuid
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.db import router
from django.utils import timezone

from apps.knowledge.artifacts import ArtifactManifest, ArtifactStorageAdapter, ArtifactType
from apps.knowledge.chunking.hierarchical import (
    ChunkTextPolicyBinding,
    ChunkingError,
    HierarchicalChunker,
    HierarchicalChunkerConfig,
    IdentityChunkTextPolicy,
    TiktokenTokenizer,
    TokenizerBinding,
)
from apps.knowledge.contracts import (
    MAX_PARSED_BLOCKS,
    MAX_PARSED_TEXT_BYTES,
    IngestionCheckpoint,
    IngestionJobStatus,
    IngestionStage,
    IngestionStats,
    ProcessingProfile,
    canonical_json_bytes,
)
from apps.knowledge.ingestion.parser_registry import (
    ParserExecutionError,
    ParserFailureKind,
    parse_verified_artifact,
)
from apps.knowledge.ingestion.persistence import (
    MAX_CHUNK_BATCH_SIZE,
    finalize_chunk_persistence,
    persist_chunk_batch,
)
from apps.knowledge.ingestion.production_security import build_production_upload_security_registry
from apps.knowledge.ingestion.state_machine import (
    DEFAULT_INGESTION_LEASE_CONFIG,
    IngestionClaim,
    IngestionLeaseConfig,
    acknowledge_ingestion_control,
    acknowledge_ingestion_checkpoint,
    claim_ingestion_job,
    fail_ingestion_job,
    heartbeat_ingestion_job,
    retry_ingestion_job,
)
from apps.knowledge.ingestion.upload_security import (
    UploadIngestionConfig,
    UploadSecurityRegistry,
    process_upload_security,
)
from apps.knowledge.models import ArtifactRevision, IngestionJob
from apps.knowledge.parsing.isolated_executor import (
    ProductionParserCapabilities,
    build_production_parser_capabilities,
)


_WORKER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}$", re.ASCII)
_PARSED_ARTIFACT_MAX_BYTES = MAX_PARSED_TEXT_BYTES + (MAX_PARSED_BLOCKS * 1_024)
_RETRYABLE_PARSER_FAILURES = frozenset(
    (
        ParserFailureKind.CAPABILITY_MISSING,
        ParserFailureKind.INTERNAL_ERROR,
        ParserFailureKind.UNAVAILABLE,
    )
)


class ProductionIngestionWorkerError(RuntimeError):
    """Fixed orchestration error that contains no Job or document material."""

    def __init__(self) -> None:
        super().__init__("Knowledge ingestion worker failed.")


@dataclass(frozen=True, slots=True)
class ProductionIngestionCapabilities:
    security_registry: UploadSecurityRegistry
    parser: ProductionParserCapabilities
    chunker: HierarchicalChunker
    storage: ArtifactStorageAdapter
    upload_config: UploadIngestionConfig
    parsed_storage_alias: str = "knowledge_parsed"
    chunk_batch_size: int = MAX_CHUNK_BATCH_SIZE

    def __post_init__(self) -> None:
        if (
            type(self.security_registry) is not UploadSecurityRegistry
            or type(self.parser) is not ProductionParserCapabilities
            or type(self.chunker) is not HierarchicalChunker
            or type(self.storage) is not ArtifactStorageAdapter
            or type(self.upload_config) is not UploadIngestionConfig
            or type(self.parsed_storage_alias) is not str
            or not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", self.parsed_storage_alias)
            or self.parsed_storage_alias
            in {self.upload_config.quarantine_alias, self.upload_config.permanent_alias}
            or type(self.chunk_batch_size) is not int
            or not 1 <= self.chunk_batch_size <= MAX_CHUNK_BATCH_SIZE
        ):
            raise ProductionIngestionWorkerError()


@dataclass(frozen=True, slots=True)
class ProductionIngestionResult:
    job_uid: uuid.UUID
    status: str
    stage: str
    version: int

    def __post_init__(self) -> None:
        if (
            type(self.job_uid) is not uuid.UUID
            or type(self.status) is not str
            or type(self.stage) is not str
            or type(self.version) is not int
            or self.version < 1
        ):
            raise ProductionIngestionWorkerError()


class DatabaseLeaseGuard:
    """Parser cancellation checkpoint with periodic transactional heartbeat."""

    def __init__(
        self,
        *,
        claim: IngestionClaim,
        config: IngestionLeaseConfig,
        using: str,
    ) -> None:
        if type(claim) is not IngestionClaim or type(config) is not IngestionLeaseConfig:
            raise ProductionIngestionWorkerError()
        self.job_uid = claim.job_uid
        self.worker_id = claim.lease_owner
        self.lease_token = claim.lease_token
        self.version = claim.version
        self.config = config
        self.using = using
        self._next_heartbeat = timezone.now()
        self._next_control_check = timezone.now()

    def checkpoint(self, *, limits) -> None:
        if limits is None:
            raise ParserExecutionError(ParserFailureKind.SECURITY)
        current = timezone.now()
        if current < self._next_control_check and current < self._next_heartbeat:
            return
        job = (
            IngestionJob.objects.using(self.using)
            .filter(pk=self.job_uid)
            .values(
                "status",
                "version",
                "lease_owner",
                "lease_token",
                "lease_expires_at",
            )
            .first()
        )
        self._next_control_check = current + timedelta(milliseconds=250)
        if (
            job is not None
            and job["status"]
            in {
                IngestionJobStatus.PAUSE_REQUESTED.value,
                IngestionJobStatus.CANCEL_REQUESTED.value,
            }
            and job["lease_owner"] == self.worker_id
            and job["lease_token"] == self.lease_token
            and job["lease_expires_at"] is not None
            and job["lease_expires_at"] > current
        ):
            self.version = job["version"]
            raise ParserExecutionError(ParserFailureKind.CANCELLED)
        if (
            job is None
            or job["status"] != IngestionJobStatus.RUNNING.value
            or job["version"] != self.version
            or job["lease_owner"] != self.worker_id
            or job["lease_token"] != self.lease_token
            or job["lease_expires_at"] is None
            or job["lease_expires_at"] <= current
        ):
            raise ParserExecutionError(ParserFailureKind.CANCELLED)
        if current >= self._next_heartbeat:
            refreshed = heartbeat_ingestion_job(
                job_uid=self.job_uid,
                expected_version=self.version,
                worker_id=self.worker_id,
                lease_token=self.lease_token,
                config=self.config,
                now=current,
                using=self.using,
            )
            self.version = refreshed.version
            interval = max(1, min(20, self.config.lease_seconds // 3))
            self._next_heartbeat = current + timedelta(seconds=interval)


def _max_upload_bytes() -> int:
    value = getattr(settings, "KNOWLEDGE_INGESTION_MAX_UPLOAD_BYTES", 50 * 1024 * 1024)
    if type(value) is not int:
        raise ProductionIngestionWorkerError()
    try:
        return UploadIngestionConfig(max_upload_bytes=value).max_upload_bytes
    except Exception:
        raise ProductionIngestionWorkerError() from None


def build_production_ingestion_capabilities() -> ProductionIngestionCapabilities:
    """Explicitly probe and freeze runtime capabilities for one claimed Job."""

    max_upload_bytes = _max_upload_bytes()
    security = build_production_upload_security_registry(max_input_bytes=max_upload_bytes)
    parser = build_production_parser_capabilities(max_input_bytes=max_upload_bytes)
    tokenizer = TiktokenTokenizer(expected_version="0.12.0")
    chunker = HierarchicalChunker(
        config=HierarchicalChunkerConfig(),
        tokenizer=TokenizerBinding(
            name=tokenizer.name,
            version=tokenizer.version,
            adapter=tokenizer,
        ),
        text_policy=ChunkTextPolicyBinding(
            version="dlp/1.0",
            adapter=IdentityChunkTextPolicy(),
        ),
    )
    return ProductionIngestionCapabilities(
        security_registry=security,
        parser=parser,
        chunker=chunker,
        storage=ArtifactStorageAdapter(),
        upload_config=UploadIngestionConfig(max_upload_bytes=max_upload_bytes),
    )


def _database_alias(using: str | None) -> str:
    return using or router.db_for_write(IngestionJob)


def _job_result(job: IngestionJob) -> ProductionIngestionResult:
    return ProductionIngestionResult(
        job_uid=job.uid,
        status=job.status,
        stage=job.stage,
        version=job.version,
    )


def _load_claimed_job(*, claim: IngestionClaim, database: str) -> IngestionJob:
    job = (
        IngestionJob.objects.using(database)
        .select_related("revision__project", "revision__artifact")
        .filter(
            pk=claim.job_uid,
            status=IngestionJobStatus.RUNNING.value,
            lease_owner=claim.lease_owner,
            lease_token=claim.lease_token,
        )
        .first()
    )
    if job is None or job.revision is None:
        raise ProductionIngestionWorkerError()
    return job


def _raw_manifest(revision: ArtifactRevision) -> ArtifactManifest:
    try:
        manifest = ArtifactManifest.model_validate(revision.raw_manifest)
    except Exception:
        raise ParserExecutionError(ParserFailureKind.SECURITY) from None
    return manifest


def _parsed_manifest(
    *,
    revision: ArtifactRevision,
    parsed_bytes: bytes,
    storage: ArtifactStorageAdapter,
    storage_alias: str,
) -> ArtifactManifest:
    return storage.put(
        stream=io.BytesIO(parsed_bytes),
        project_uid=revision.project.uid,
        artifact_type=ArtifactType.SOURCE_PARSED,
        artifact_uid=revision.uid,
        created_at=revision.created_at,
        content_type="application/json",
        storage_alias=storage_alias,
        max_bytes=_PARSED_ARTIFACT_MAX_BYTES,
    )


def _checkpoint(
    *,
    job: IngestionJob,
    stage: IngestionStage,
    version: int,
    manifest: ArtifactManifest,
) -> dict[str, object]:
    return IngestionCheckpoint(
        stage=stage,
        manifest_uid=str(manifest.artifact_uid),
        manifest_sha256=manifest.sha256,
        batch_offset=job.checkpoint["batch_offset"],
        batch_count=job.checkpoint["batch_count"],
        expected_version=version + 1,
    ).model_dump(mode="json")


def _stats_for_parsed(job: IngestionJob, *, blocks: int, pages: int) -> dict[str, object]:
    values = copy.deepcopy(job.stats)
    values["blocks_parsed"] = blocks
    values["pages_processed"] = pages
    return IngestionStats.model_validate(values).model_dump(mode="json")


def _retry_claim(
    *,
    claim: IngestionClaim,
    expected_version: int,
    error_code: str,
    error: BaseException,
    lease_config: IngestionLeaseConfig,
    database: str,
) -> ProductionIngestionResult:
    job = retry_ingestion_job(
        job_uid=claim.job_uid,
        expected_version=expected_version,
        worker_id=claim.lease_owner,
        lease_token=claim.lease_token,
        error_code=error_code,
        error=error,
        config=lease_config,
        using=database,
    )
    return _job_result(job)


def _fail_claim(
    *,
    claim: IngestionClaim,
    expected_version: int,
    error_code: str,
    error: BaseException,
    database: str,
) -> ProductionIngestionResult:
    job = fail_ingestion_job(
        job_uid=claim.job_uid,
        expected_version=expected_version,
        worker_id=claim.lease_owner,
        lease_token=claim.lease_token,
        error_code=error_code,
        error=error,
        using=database,
    )
    return _job_result(job)


def _acknowledge_control(
    *,
    claim: IngestionClaim,
    expected_version: int,
    database: str,
) -> ProductionIngestionResult | None:
    status = (
        IngestionJob.objects.using(database)
        .filter(
            pk=claim.job_uid,
            version=expected_version,
            lease_owner=claim.lease_owner,
            lease_token=claim.lease_token,
        )
        .values_list("status", flat=True)
        .first()
    )
    if status not in {
        IngestionJobStatus.PAUSE_REQUESTED.value,
        IngestionJobStatus.CANCEL_REQUESTED.value,
    }:
        return None
    job = acknowledge_ingestion_control(
        job_uid=claim.job_uid,
        expected_version=expected_version,
        worker_id=claim.lease_owner,
        lease_token=claim.lease_token,
        using=database,
    )
    return _job_result(job)


def run_production_ingestion_job(
    *,
    job_uid: uuid.UUID | str,
    expected_version: int,
    worker_id: str,
    capabilities: ProductionIngestionCapabilities | None = None,
    lease_config: IngestionLeaseConfig = DEFAULT_INGESTION_LEASE_CONFIG,
    using: str | None = None,
) -> ProductionIngestionResult:
    """Claim and recover one upload Job through final chunk publication."""

    if type(worker_id) is not str or _WORKER_RE.fullmatch(worker_id) is None:
        raise ProductionIngestionWorkerError()
    database = _database_alias(using)
    claim = claim_ingestion_job(
        job_uid=job_uid,
        expected_version=expected_version,
        worker_id=worker_id,
        config=lease_config,
        using=database,
    )
    if capabilities is None:
        try:
            capabilities = build_production_ingestion_capabilities()
        except Exception as error:
            return _retry_claim(
                claim=claim,
                expected_version=claim.version,
                error_code="ingestion_capability_unavailable",
                error=error,
                lease_config=lease_config,
                database=database,
            )
    if type(capabilities) is not ProductionIngestionCapabilities:
        error = ProductionIngestionWorkerError()
        return _retry_claim(
            claim=claim,
            expected_version=claim.version,
            error_code="ingestion_capability_unavailable",
            error=error,
            lease_config=lease_config,
            database=database,
        )

    job = _load_claimed_job(claim=claim, database=database)
    if job.stage in {
        IngestionStage.RECEIVED.value,
        IngestionStage.QUARANTINED.value,
        IngestionStage.SECURITY_VALIDATED.value,
        IngestionStage.RAW_STORED.value,
    }:
        security_result = process_upload_security(
            job_uid=claim.job_uid,
            expected_version=job.version,
            worker_id=claim.lease_owner,
            lease_token=claim.lease_token,
            registry=capabilities.security_registry,
            quarantine_storage=capabilities.storage,
            permanent_storage=capabilities.storage,
            config=capabilities.upload_config,
            lease_config=lease_config,
            using=database,
        )
        if security_result.status != IngestionJobStatus.RUNNING.value:
            return ProductionIngestionResult(
                job_uid=security_result.job_uid,
                status=security_result.status,
                stage=security_result.stage,
                version=security_result.version,
            )
        job = _load_claimed_job(
            claim=IngestionClaim(
                job_uid=claim.job_uid,
                lease_owner=claim.lease_owner,
                lease_token=claim.lease_token,
                lease_expires_at=claim.lease_expires_at,
                version=security_result.version,
                attempt=claim.attempt,
                stage=security_result.stage,
            ),
            database=database,
        )
        claim = IngestionClaim(
            job_uid=claim.job_uid,
            lease_owner=claim.lease_owner,
            lease_token=claim.lease_token,
            lease_expires_at=job.lease_expires_at,
            version=job.version,
            attempt=claim.attempt,
            stage=job.stage,
        )

    guard = DatabaseLeaseGuard(claim=claim, config=lease_config, using=database)
    try:
        revision = job.revision
        raw_manifest = _raw_manifest(revision)
        parsed_result = parse_verified_artifact(
            revision=revision,
            raw_manifest=raw_manifest,
            storage=capabilities.storage,
            registry=capabilities.parser.registry,
            limits=capabilities.parser.limits,
            guard=guard,
        )
        parsed_bytes = canonical_json_bytes(
            parsed_result.document.model_dump(mode="json"),
            max_bytes=_PARSED_ARTIFACT_MAX_BYTES,
        )
        parsed_manifest = _parsed_manifest(
            revision=revision,
            parsed_bytes=parsed_bytes,
            storage=capabilities.storage,
            storage_alias=capabilities.parsed_storage_alias,
        )
        capabilities.storage.verify(manifest=parsed_manifest)
        job.refresh_from_db(using=database)
        if job.stage == IngestionStage.RAW_STORED.value:
            pages = parsed_result.document.attributes.page_count or 0
            job = acknowledge_ingestion_checkpoint(
                job_uid=job.uid,
                expected_version=guard.version,
                worker_id=claim.lease_owner,
                lease_token=claim.lease_token,
                target_stage=IngestionStage.PARSED,
                checkpoint=_checkpoint(
                    job=job,
                    stage=IngestionStage.PARSED,
                    version=guard.version,
                    manifest=parsed_manifest,
                ),
                stats=_stats_for_parsed(
                    job,
                    blocks=len(parsed_result.document.blocks),
                    pages=pages,
                ),
                using=database,
            )
            guard.version = job.version

        profile = ProcessingProfile.model_validate(revision.processing_profile)
        chunking_result = capabilities.chunker.chunk(
            revision_uid=str(revision.uid),
            document=parsed_result.document,
            processing_profile=profile,
        )
        job.refresh_from_db(using=database)
        if job.stage == IngestionStage.PARSED.value:
            job = acknowledge_ingestion_checkpoint(
                job_uid=job.uid,
                expected_version=guard.version,
                worker_id=claim.lease_owner,
                lease_token=claim.lease_token,
                target_stage=IngestionStage.CHUNKED,
                checkpoint=_checkpoint(
                    job=job,
                    stage=IngestionStage.CHUNKED,
                    version=guard.version,
                    manifest=parsed_manifest,
                ),
                stats=job.stats,
                using=database,
            )
            guard.version = job.version

        offset = job.checkpoint["batch_offset"]
        while offset < len(chunking_result.chunks):
            receipt = persist_chunk_batch(
                job_uid=job.uid,
                expected_version=guard.version,
                worker_id=claim.lease_owner,
                lease_token=claim.lease_token,
                parsed_result=parsed_result,
                parsed_manifest=parsed_manifest,
                chunking_result=chunking_result,
                batch_offset=offset,
                batch_size=capabilities.chunk_batch_size,
                using=database,
            )
            guard.version = receipt.version
            offset = receipt.next_offset
        final = finalize_chunk_persistence(
            job_uid=job.uid,
            expected_version=guard.version,
            worker_id=claim.lease_owner,
            lease_token=claim.lease_token,
            parsed_result=parsed_result,
            parsed_manifest=parsed_manifest,
            chunking_result=chunking_result,
            expected_chunk_count=len(chunking_result.chunks),
            expected_chunk_set_hash=chunking_result.chunk_set_hash,
            using=database,
        )
        return ProductionIngestionResult(
            job_uid=final.job_uid,
            status=IngestionJobStatus.SUCCEEDED.value,
            stage=IngestionStage.COMPLETED.value,
            version=final.version,
        )
    except ParserExecutionError as error:
        if error.kind is ParserFailureKind.CANCELLED:
            controlled = _acknowledge_control(
                claim=claim,
                expected_version=guard.version,
                database=database,
            )
            if controlled is not None:
                return controlled
            raise ProductionIngestionWorkerError() from None
        code = error.safe_code
        if error.kind in _RETRYABLE_PARSER_FAILURES:
            return _retry_claim(
                claim=claim,
                expected_version=guard.version,
                error_code=code,
                error=error,
                lease_config=lease_config,
                database=database,
            )
        return _fail_claim(
            claim=claim,
            expected_version=guard.version,
            error_code=code,
            error=error,
            database=database,
        )
    except ChunkingError as error:
        return _fail_claim(
            claim=claim,
            expected_version=guard.version,
            error_code=error.safe_code,
            error=error,
            database=database,
        )
    except Exception as error:
        return _retry_claim(
            claim=claim,
            expected_version=guard.version,
            error_code="ingestion_internal_error",
            error=error,
            lease_config=lease_config,
            database=database,
        )


__all__ = [
    "DatabaseLeaseGuard",
    "ProductionIngestionCapabilities",
    "ProductionIngestionResult",
    "ProductionIngestionWorkerError",
    "build_production_ingestion_capabilities",
    "run_production_ingestion_job",
]
