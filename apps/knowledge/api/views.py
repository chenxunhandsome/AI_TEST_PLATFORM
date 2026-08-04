"""Flag-gated, project-scoped WP-201 knowledge control-plane API."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import models, transaction
from django.http import Http404
from django.urls import reverse
from rest_framework import status
from rest_framework.exceptions import (
    AuthenticationFailed,
    NotAuthenticated,
    ParseError,
    PermissionDenied,
    UnsupportedMediaType,
)
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.core.identifiers import UUID7ValidationError, parse_uuid7
from apps.knowledge.artifacts import ArtifactStorageAdapter
from apps.knowledge.contracts import ProcessingProfile
from apps.knowledge.ingestion.upload_security import (
    UploadIdempotencyConflictError,
    UploadIngestionConfig,
    UploadReceipt,
    UploadSecurityError,
    receive_upload,
)
from apps.knowledge.knowledge_models import (
    ArtifactRevision,
    IngestionJob,
    KnowledgeArtifact,
    KnowledgeChunk,
)
from apps.knowledge.retrieval.surface import (
    KnowledgeVectorSearchRequest,
    VectorSearchError,
    execute_vector_search,
    resolve_vector_search_runtime,
)
from apps.projects.models import Project, ProjectMember
from backend.feature_flags import (
    knowledge_ingestion_read_enabled,
    knowledge_ingestion_write_enabled,
    knowledge_vector_search_enabled,
)


_AUDIT_ROLES = frozenset({"owner", "admin"})
_WRITE_ROLES = frozenset({"owner", "admin"})
_CURRENT_REVISION_STATUSES = frozenset(
    {"chunks_ready", "indexing", "ready", "degraded"}
)
_MAX_PLATFORM_UPLOAD_BYTES = 512 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class _ProjectAccess:
    project: Project
    role: str

    @property
    def can_audit(self) -> bool:
        return self.role in _AUDIT_ROLES


def _response(payload: Any, *, status_code: int = status.HTTP_200_OK) -> Response:
    response = Response(payload, status=status_code)
    response["Cache-Control"] = "no-store"
    return response


def _error(code: str, status_code: int) -> Response:
    return _response({"code": code}, status_code=status_code)


def _gate_enabled(kind: str) -> bool:
    try:
        if kind == "write":
            return knowledge_ingestion_write_enabled()
        if kind == "read":
            return knowledge_ingestion_read_enabled()
        if kind == "vector_search":
            return knowledge_vector_search_enabled()
    except ImproperlyConfigured:
        return False
    raise RuntimeError("Unknown knowledge API gate.")


class _KnowledgeGateMixin:
    gate_kind = "read"
    permission_classes = (IsAuthenticated,)

    def initial(self, request, *args, **kwargs):
        if not _gate_enabled(self.gate_kind):
            raise Http404
        return super().initial(request, *args, **kwargs)


class _KnowledgeReadView(_KnowledgeGateMixin, APIView):
    gate_kind = "read"


class _KnowledgeWriteView(_KnowledgeGateMixin, APIView):
    gate_kind = "write"


def _search_error(
    code: str,
    status_code: int,
    *,
    trace_id: str | None = None,
) -> Response:
    messages = {
        "knowledge_search_authentication_required": "Authentication is required.",
        "knowledge_search_forbidden": "Project access is forbidden.",
        "knowledge_search_invalid": "The knowledge search request is invalid.",
        "knowledge_search_not_found": "The knowledge search endpoint is unavailable.",
        "knowledge_search_unavailable": "Knowledge search is unavailable.",
        "knowledge_search_authorization_changed": (
            "Knowledge search authorization changed during the request."
        ),
    }
    safe_code = code if code in messages else "knowledge_search_unavailable"
    return _response(
        {
            "code": safe_code,
            "message": messages[safe_code],
            "details": {},
            "trace_id": trace_id,
            "retryable": False,
        },
        status_code=status_code,
    )


def _project_access_for_uid(request, project_uid) -> _ProjectAccess | None:
    project = Project.objects.filter(uid=project_uid).first()
    if project is None:
        return None
    user = request.user
    if user.is_superuser or project.owner_id == user.pk:
        role = "owner"
    else:
        role = (
            ProjectMember.objects.filter(project=project, user=user)
            .values_list("role", flat=True)
            .first()
        )
    if role is None:
        return None
    return _ProjectAccess(project=project, role=role)


class KnowledgeVectorSearchView(_KnowledgeGateMixin, APIView):
    """Closed WP-202 search API backed by an explicitly injected runtime."""

    gate_kind = "vector_search"

    def handle_exception(self, exc):
        if isinstance(exc, Http404):
            return _search_error(
                "knowledge_search_not_found",
                status.HTTP_404_NOT_FOUND,
            )
        if isinstance(exc, (NotAuthenticated, AuthenticationFailed)):
            return _search_error(
                "knowledge_search_authentication_required",
                status.HTTP_401_UNAUTHORIZED,
            )
        if isinstance(exc, PermissionDenied):
            return _search_error(
                "knowledge_search_forbidden",
                status.HTTP_403_FORBIDDEN,
            )
        if isinstance(exc, (ParseError, UnsupportedMediaType)):
            return _search_error(
                "knowledge_search_invalid",
                status.HTTP_400_BAD_REQUEST,
            )
        return super().handle_exception(exc)

    def post(self, request):
        try:
            search_request = KnowledgeVectorSearchRequest.from_payload(request.data)
        except VectorSearchError:
            return _search_error(
                "knowledge_search_invalid",
                status.HTTP_400_BAD_REQUEST,
            )

        access = _project_access_for_uid(request, search_request.project_uid)
        if access is None:
            return _search_error(
                "knowledge_search_forbidden",
                status.HTTP_403_FORBIDDEN,
            )

        runtime = resolve_vector_search_runtime()
        if runtime is None:
            return _search_error(
                "knowledge_search_unavailable",
                status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        try:
            result = execute_vector_search(
                runtime=runtime,
                search_request=search_request,
                project=access.project,
                user=request.user,
                role=access.role,
            )
        except VectorSearchError as exc:
            return _search_error(
                exc.code,
                status.HTTP_503_SERVICE_UNAVAILABLE,
                trace_id=exc.trace_uid,
            )
        return _response(result.model_dump(mode="json"))


def _project_access(
    request,
    *,
    write: bool,
) -> tuple[_ProjectAccess | None, Response | None]:
    raw_uid = request.query_params.get("project_uid")
    try:
        project_uid = parse_uuid7(raw_uid)
    except (TypeError, UUID7ValidationError):
        return None, _error(
            "knowledge_project_selector_invalid",
            status.HTTP_400_BAD_REQUEST,
        )

    project = Project.objects.filter(uid=project_uid).first()
    if project is None:
        return None, _error(
            "knowledge_project_forbidden",
            status.HTTP_403_FORBIDDEN,
        )

    user = request.user
    if user.is_superuser or project.owner_id == user.pk:
        role = "owner"
    else:
        role = (
            ProjectMember.objects.filter(project=project, user=user)
            .values_list("role", flat=True)
            .first()
        )
    if role is None or (write and role not in _WRITE_ROLES):
        return None, _error(
            "knowledge_project_forbidden",
            status.HTTP_403_FORBIDDEN,
        )
    return _ProjectAccess(project=project, role=role), None


def _iso(value):
    return None if value is None else value.isoformat()


def _artifact_payload(artifact: KnowledgeArtifact) -> dict[str, object]:
    return {
        "uid": str(artifact.uid),
        "artifact_kind": artifact.artifact_kind,
        "title": artifact.title,
        "status": artifact.status,
        "current_revision_uid": str(artifact.current_revision_id),
        "created_at": _iso(artifact.created_at),
        "updated_at": _iso(artifact.updated_at),
    }


def _revision_payload(revision: ArtifactRevision) -> dict[str, object]:
    return {
        "uid": str(revision.uid),
        "artifact_uid": str(revision.artifact_id),
        "revision_number": revision.revision_number,
        "status": revision.status,
        "raw_size_bytes": revision.raw_size,
        "raw_content_sha256": revision.raw_content_hash,
        "processing_profile_sha256": revision.processing_profile_hash,
        "identity_sha256": revision.identity_hash,
        "detected_mime": revision.detected_mime,
        "parser_name": revision.parser_name,
        "parser_version": revision.parser_version,
        "normalizer_version": revision.normalizer_version,
        "chunker_version": revision.chunker_version,
        "tokenizer_name": revision.tokenizer_name,
        "tokenizer_version": revision.tokenizer_version,
        "chunk_set_sha256": revision.chunk_set_hash,
        "chunk_count": revision.chunk_count,
        "safe_error_code": revision.safe_error_code,
        "created_at": _iso(revision.created_at),
        "updated_at": _iso(revision.updated_at),
    }


def _job_payload(job: IngestionJob) -> dict[str, object]:
    return {
        "uid": str(job.uid),
        "artifact_uid": None if job.artifact_id is None else str(job.artifact_id),
        "revision_uid": None if job.revision_id is None else str(job.revision_id),
        "job_type": job.job_type,
        "status": job.status,
        "stage": job.stage,
        "version": job.version,
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "safe_error_code": job.safe_error_code,
        "started_at": _iso(job.started_at),
        "completed_at": _iso(job.completed_at),
        "created_at": _iso(job.created_at),
        "updated_at": _iso(job.updated_at),
    }


def _chunk_payload(chunk: KnowledgeChunk) -> dict[str, object]:
    return {
        "uid": chunk.uid,
        "revision_uid": str(chunk.revision_id),
        "ordinal": chunk.ordinal,
        "parent_uid": chunk.parent_id,
        "chunk_kind": chunk.chunk_kind,
        "structural_path_sha256": chunk.structural_path_hash,
        "source_text_sha256": chunk.source_text_hash,
        "search_text_sha256": chunk.search_text_hash,
        "token_count": chunk.token_count,
        "derived": chunk.derived,
        "created_at": _iso(chunk.created_at),
    }


def _default_processing_profile() -> dict[str, object]:
    return ProcessingProfile(
        security_policy_version="security/1.0",
        mime_policy_version="mime/1.0",
        parser_registry_version="parser-registry/1.0",
        parser_route_policy_version="parser-route/1.0",
        tokenizer_version="0.12.0",
        dlp_policy_version="dlp/1.0",
    ).model_dump(mode="json")


def _max_upload_bytes() -> int:
    value = getattr(
        settings,
        "KNOWLEDGE_INGESTION_MAX_UPLOAD_BYTES",
        50 * 1024 * 1024,
    )
    if type(value) is not int or not 1 <= value <= _MAX_PLATFORM_UPLOAD_BYTES:
        raise ImproperlyConfigured(
            "KNOWLEDGE_INGESTION_MAX_UPLOAD_BYTES must be a bounded integer."
        )
    return value


def receive_http_upload(
    *,
    uploaded_file,
    title,
    artifact_uid,
    idempotency_key,
    project,
    requested_by,
    max_upload_bytes,
) -> UploadReceipt:
    """Bind HTTP input to the private storage adapter and frozen profile."""

    return receive_upload(
        stream=uploaded_file,
        filename=uploaded_file.name,
        title=title,
        processing_profile=_default_processing_profile(),
        project=project,
        requested_by=requested_by,
        quarantine_storage=ArtifactStorageAdapter(),
        config=UploadIngestionConfig(max_upload_bytes=max_upload_bytes),
        declared_length=uploaded_file.size,
        idempotency_key=idempotency_key,
        artifact_uid=artifact_uid,
    )


def dispatch_upload_receipt(receipt: UploadReceipt) -> None:
    """Schedule only safe identifiers after the upload receipt commits."""

    if type(receipt) is not UploadReceipt or receipt.status not in {"queued", "retry_wait"}:
        return
    job_uid = str(receipt.job_uid)
    expected_version = receipt.version
    worker_id = f"knowledge-upload-{uuid.uuid4()}"

    def dispatch() -> None:
        try:
            from apps.knowledge.tasks import process_knowledge_ingestion

            process_knowledge_ingestion.delay(job_uid, expected_version, worker_id)
        except Exception:
            pass

    transaction.on_commit(dispatch)


class KnowledgeUploadView(_KnowledgeWriteView):
    def post(self, request):
        access, denied = _project_access(request, write=True)
        if denied is not None:
            return denied
        assert access is not None

        try:
            max_upload_bytes = _max_upload_bytes()
        except ImproperlyConfigured:
            return _error(
                "knowledge_upload_unavailable",
                status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        uploaded_file = request.FILES.get("file")
        if uploaded_file is None:
            return _error("knowledge_upload_invalid", status.HTTP_400_BAD_REQUEST)
        if type(uploaded_file.size) is not int or uploaded_file.size < 0:
            return _error("knowledge_upload_invalid", status.HTTP_400_BAD_REQUEST)
        if uploaded_file.size > max_upload_bytes:
            return _error(
                "knowledge_upload_too_large",
                status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )

        try:
            receipt = receive_http_upload(
                uploaded_file=uploaded_file,
                title=request.data.get("title"),
                artifact_uid=request.data.get("artifact_uid"),
                idempotency_key=request.headers.get("Idempotency-Key"),
                project=access.project,
                requested_by=request.user,
                max_upload_bytes=max_upload_bytes,
            )
            dispatch_upload_receipt(receipt)
        except UploadIdempotencyConflictError:
            return _error(
                "knowledge_idempotency_conflict",
                status.HTTP_409_CONFLICT,
            )
        except UploadSecurityError:
            return _error("knowledge_upload_invalid", status.HTTP_400_BAD_REQUEST)

        status_url = reverse("knowledge:sync-job-detail", args=[receipt.job_uid])
        status_url = f"{status_url}?project_uid={access.project.uid}"
        return _response(
            {
                "job_uid": str(receipt.job_uid),
                "artifact_uid": str(receipt.artifact_uid),
                "revision_uid": str(receipt.revision_uid),
                "status_url": status_url,
                "deduplicated": receipt.deduplicated,
            },
            status_code=status.HTTP_202_ACCEPTED,
        )


class IngestionJobDetailView(_KnowledgeReadView):
    def get(self, request, uid):
        access, denied = _project_access(request, write=False)
        if denied is not None:
            return denied
        assert access is not None
        job = IngestionJob.objects.filter(uid=uid, project=access.project).first()
        if job is None:
            return _error("knowledge_resource_not_found", status.HTTP_404_NOT_FOUND)
        return _response(_job_payload(job))


class KnowledgeArtifactListView(_KnowledgeReadView):
    def get(self, request):
        access, denied = _project_access(request, write=False)
        if denied is not None:
            return denied
        assert access is not None
        artifacts = (
            KnowledgeArtifact.objects.filter(
                project=access.project,
                status="active",
                current_revision__status__in=_CURRENT_REVISION_STATUSES,
            )
            .select_related("current_revision")
            .order_by("created_at", "uid")
        )
        return _response({"results": [_artifact_payload(item) for item in artifacts]})


class ArtifactRevisionListView(_KnowledgeReadView):
    def get(self, request, artifact_uid):
        access, denied = _project_access(request, write=False)
        if denied is not None:
            return denied
        assert access is not None
        artifact = KnowledgeArtifact.objects.filter(
            uid=artifact_uid,
            project=access.project,
        ).first()
        if artifact is None:
            return _error("knowledge_resource_not_found", status.HTTP_404_NOT_FOUND)
        revisions = ArtifactRevision.objects.filter(
            project=access.project,
            artifact=artifact,
        )
        if not access.can_audit:
            revisions = revisions.filter(
                uid=artifact.current_revision_id,
                status__in=_CURRENT_REVISION_STATUSES,
            )
        return _response({
            "results": [
                _revision_payload(item)
                for item in revisions.order_by("revision_number")
            ]
        })


class ArtifactRevisionDetailView(_KnowledgeReadView):
    def get(self, request, uid):
        access, denied = _project_access(request, write=False)
        if denied is not None:
            return denied
        assert access is not None
        revisions = ArtifactRevision.objects.filter(uid=uid, project=access.project)
        if not access.can_audit:
            revisions = revisions.filter(
                artifact__current_revision_id=uid,
                status__in=_CURRENT_REVISION_STATUSES,
            )
        revision = revisions.first()
        if revision is None:
            return _error("knowledge_resource_not_found", status.HTTP_404_NOT_FOUND)
        return _response(_revision_payload(revision))


class KnowledgeChunkDetailView(_KnowledgeReadView):
    def get(self, request, uid):
        access, denied = _project_access(request, write=False)
        if denied is not None:
            return denied
        assert access is not None
        chunks = KnowledgeChunk.objects.filter(uid=uid, project=access.project)
        if not access.can_audit:
            chunks = chunks.filter(
                revision__artifact__current_revision_id=models.F("revision_id"),
                revision__status__in=_CURRENT_REVISION_STATUSES,
            )
        chunk = chunks.first()
        if chunk is None:
            return _error("knowledge_resource_not_found", status.HTTP_404_NOT_FOUND)
        return _response(_chunk_payload(chunk))
