"""Typed, fail-closed Qdrant boundary for WP-202 collection governance.

The module owns the reviewed SDK bridge, exact collection/index shape,
mandatory ACL-filter compilation, and administrative init/check operations.
It does not register projection handlers or expose a business retrieval
client. Constructing the SDK wrapper does not perform network I/O.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import uuid
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError, version
from typing import Final, Protocol
from urllib.parse import urlsplit

from httpx import TimeoutException as HTTPXTimeoutException
from qdrant_client import AsyncQdrantClient, QdrantClient, models
from qdrant_client.http.models import QueryResponse as HttpQueryResponse
from qdrant_client.http.models import ScoredPoint

from apps.knowledge.contracts import canonical_json_bytes
from apps.knowledge.embeddings.contracts import DenseVector
from apps.knowledge.retrieval.contracts import (
    ACTIVE_COLLECTION_ALIAS,
    MandatoryACLFilter,
    QdrantCollectionCompatibility,
    parse_physical_collection_name,
)
from apps.knowledge.retrieval.filtered import (
    MAX_QDRANT_PREFETCH,
    QDRANT_AUTHORIZATION_PAYLOAD_FIELDS,
    FilteredQdrantCandidate,
    QdrantCandidatePayload,
    QdrantReadError,
    QdrantReadErrorCode,
    RetrievalScope,
)
from apps.knowledge.retrieval.lexical import SparseVectorPrimitive


QDRANT_CLIENT_VERSION: Final = "1.18.0"
QDRANT_CLIENT_LICENSE: Final = "Apache-2.0"
QDRANT_CLIENT_WHEEL_SHA256: Final = (
    "093aa8cf8a420ee3ad2a68b007e1378d7992b2600e0b53c193fc172674f659cd"
)
QDRANT_HTTP_TIMEOUT_SECONDS: Final = 30

KEYWORD_INDEX_FIELDS: Final = (
    "schema_version",
    "record_kind",
    "project_uid",
    "source_uid",
    "artifact_uid",
    "revision_uid",
    "chunk_uid",
    "source_type",
    "artifact_kind",
    "artifact_status",
    "chunk_kind",
    "projection_state",
    "acl_mode",
    "acl_hash",
    "acl_allow_hashes",
    "acl_deny_hashes",
    "collection_compatibility_hash",
    "language",
)
BOOL_INDEX_FIELDS: Final = ("is_current", "derived")
INTEGER_INDEX_FIELDS: Final = ("revision_number", "ordinal")
DATETIME_INDEX_FIELDS: Final = ("remote_updated_at",)

_HOST_RE: Final = re.compile(
    r"^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$",
    re.ASCII,
)


class QdrantBoundaryError(RuntimeError):
    """Input-free failure carrying only a stable operator-safe code."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)

    def __repr__(self) -> str:
        return f"{type(self).__name__}(code={self.code!r})"


def ensure_locked_qdrant_client() -> None:
    """Fail closed when the runtime does not match the reviewed SDK build."""

    try:
        installed = version("qdrant-client")
    except PackageNotFoundError:
        raise QdrantBoundaryError("qdrant_client_unavailable") from None
    if installed != QDRANT_CLIENT_VERSION:
        raise QdrantBoundaryError("qdrant_client_version_mismatch")


@dataclass(frozen=True, slots=True, repr=False)
class TrustedQdrantEndpoint:
    """Loopback HTTP or explicitly allowlisted non-loopback HTTPS endpoint."""

    base_url: str = field(repr=False)
    allowed_hosts: tuple[str, ...] = field(default=(), repr=False)
    is_loopback: bool = field(init=False)

    def __post_init__(self) -> None:
        if (
            type(self.base_url) is not str
            or type(self.allowed_hosts) is not tuple
            or "\\" in self.base_url
            or any(
                ord(character) < 32 or ord(character) == 127
                for character in self.base_url
            )
        ):
            self._invalid()

        allowlist: set[str] = set()
        for value in self.allowed_hosts:
            if type(value) is not str:
                self._invalid()
            normalized = value.lower()
            if _HOST_RE.fullmatch(normalized) is None:
                try:
                    ipaddress.ip_address(normalized)
                except ValueError:
                    self._invalid()
            allowlist.add(normalized)

        parsed = urlsplit(self.base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.hostname is None
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            self._invalid()
        try:
            parsed.port
        except ValueError:
            self._invalid()

        host = parsed.hostname.lower()
        loopback = host == "localhost"
        if not loopback:
            try:
                loopback = ipaddress.ip_address(host).is_loopback
            except ValueError:
                if _HOST_RE.fullmatch(host) is None:
                    self._invalid()
        if not loopback and (parsed.scheme != "https" or host not in allowlist):
            self._invalid()

        object.__setattr__(self, "base_url", self.base_url.rstrip("/"))
        object.__setattr__(self, "allowed_hosts", tuple(sorted(allowlist)))
        object.__setattr__(self, "is_loopback", loopback)

    @staticmethod
    def _invalid() -> None:
        raise QdrantBoundaryError("configuration_invalid")

    def __repr__(self) -> str:
        return "TrustedQdrantEndpoint(redacted)"


@dataclass(frozen=True, slots=True)
class PayloadIndexDefinition:
    field_name: str
    schema: models.PayloadSchemaType


PAYLOAD_INDEX_DEFINITIONS: Final = tuple(
    PayloadIndexDefinition(name, models.PayloadSchemaType.KEYWORD)
    for name in KEYWORD_INDEX_FIELDS
) + tuple(
    PayloadIndexDefinition(name, models.PayloadSchemaType.BOOL)
    for name in BOOL_INDEX_FIELDS
) + tuple(
    PayloadIndexDefinition(name, models.PayloadSchemaType.INTEGER)
    for name in INTEGER_INDEX_FIELDS
) + tuple(
    PayloadIndexDefinition(name, models.PayloadSchemaType.DATETIME)
    for name in DATETIME_INDEX_FIELDS
)


@dataclass(frozen=True, slots=True)
class QdrantCollectionSpec:
    compatibility: QdrantCollectionCompatibility
    physical_name: str

    def __post_init__(self) -> None:
        if type(self.compatibility) is not QdrantCollectionCompatibility:
            raise QdrantBoundaryError("configuration_invalid")
        try:
            digest, _build = parse_physical_collection_name(self.physical_name)
        except Exception:
            raise QdrantBoundaryError("configuration_invalid") from None
        if digest != self.compatibility.compatibility_hash:
            raise QdrantBoundaryError("configuration_invalid")

    @property
    def compatibility_hash(self) -> str:
        return self.compatibility.compatibility_hash

    def dense_vectors_config(self) -> dict[str, models.VectorParams]:
        return {
            "dense": models.VectorParams(
                size=1024,
                distance=models.Distance.COSINE,
                on_disk=False,
            )
        }

    def sparse_vectors_config(self) -> dict[str, models.SparseVectorParams]:
        return {
            "lexical": models.SparseVectorParams(
                index=models.SparseIndexParams(on_disk=False),
            )
        }

    def typed_configuration_payload(self) -> dict[str, object]:
        return {
            "on_disk_payload": False,
            "quantization_config": None,
            "replication_factor": 1,
            "shard_number": 1,
            "sparse_vectors_config": {
                name: value.model_dump(mode="json", exclude_none=True)
                for name, value in self.sparse_vectors_config().items()
            },
            "vectors_config": {
                name: value.model_dump(mode="json", exclude_none=True)
                for name, value in self.dense_vectors_config().items()
            },
        }

    def canonical_typed_configuration(self) -> bytes:
        return canonical_json_bytes(self.typed_configuration_payload())


def build_collection_spec(
    compatibility: QdrantCollectionCompatibility,
    *,
    build_number: int,
) -> QdrantCollectionSpec:
    if (
        type(compatibility) is not QdrantCollectionCompatibility
        or type(build_number) is not int
    ):
        raise QdrantBoundaryError("configuration_invalid")
    try:
        physical_name = compatibility.physical_name(build_number=build_number)
    except Exception:
        raise QdrantBoundaryError("configuration_invalid") from None
    return QdrantCollectionSpec(
        compatibility=compatibility,
        physical_name=physical_name,
    )


def compile_mandatory_acl_filter(contract: MandatoryACLFilter) -> models.Filter:
    """Compile the provider-neutral mandatory filter with SDK typed models."""

    if type(contract) is not MandatoryACLFilter:
        raise QdrantBoundaryError("configuration_invalid")
    principals = list(contract.request_principal_hashes)

    def exact(key: str, value: str | bool) -> models.FieldCondition:
        return models.FieldCondition(key=key, match=models.MatchValue(value=value))

    restricted = models.Filter(
        must=[
            models.FieldCondition(
                key="acl_mode",
                match=models.MatchAny(any=["source_acl", "restricted"]),
            ),
            models.FieldCondition(
                key="acl_allow_hashes",
                match=models.MatchAny(any=principals),
            ),
        ],
        must_not=[
            models.FieldCondition(
                key="acl_deny_hashes",
                match=models.MatchAny(any=principals),
            )
        ],
    )
    return models.Filter(
        must=[
            exact("record_kind", "chunk"),
            exact("schema_version", "knowledge-qdrant-point/1.0"),
            exact(
                "collection_compatibility_hash",
                contract.collection_compatibility_hash,
            ),
            exact("project_uid", contract.project_uid),
            exact("artifact_status", "active"),
            exact("projection_state", "ready"),
            exact("is_current", True),
            models.Filter(
                min_should=models.MinShould(
                    conditions=[exact("acl_mode", "project"), restricted],
                    min_count=1,
                )
            ),
        ]
    )


def serialized_filter_payload(contract: MandatoryACLFilter) -> dict[str, object]:
    payload = compile_mandatory_acl_filter(contract).model_dump(
        mode="json",
        exclude_none=True,
    )
    if type(payload) is not dict:
        raise QdrantBoundaryError("verification_failed")
    return payload


def compile_filtered_retrieval_filter(
    mandatory: MandatoryACLFilter,
    scope: RetrievalScope,
) -> models.Filter:
    """Append only closed outer-most conditions to the mandatory filter."""

    if type(mandatory) is not MandatoryACLFilter or type(scope) is not RetrievalScope:
        raise QdrantReadError(QdrantReadErrorCode.CONFIGURATION_INVALID)
    base = compile_mandatory_acl_filter(mandatory)
    outer_must = list(base.must or [])
    if scope.source_uids:
        outer_must.append(
            models.FieldCondition(
                key="source_uid",
                match=models.MatchAny(any=list(scope.source_uids)),
            )
        )
    if scope.artifact_kinds:
        outer_must.append(
            models.FieldCondition(
                key="artifact_kind",
                match=models.MatchAny(
                    any=[item.value for item in scope.artifact_kinds]
                ),
            )
        )
    if not scope.include_derived:
        outer_must.append(
            models.FieldCondition(
                key="derived",
                match=models.MatchValue(value=False),
            )
        )
    return models.Filter(must=outer_must)


def serialized_filtered_retrieval_filter(
    mandatory: MandatoryACLFilter,
    scope: RetrievalScope,
) -> dict[str, object]:
    payload = compile_filtered_retrieval_filter(mandatory, scope).model_dump(
        mode="json",
        exclude_none=True,
    )
    if type(payload) is not dict:
        raise QdrantReadError(QdrantReadErrorCode.RESPONSE_INVALID)
    return payload


def _contains_timeout(error: BaseException) -> bool:
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(
            current,
            (asyncio.TimeoutError, TimeoutError, HTTPXTimeoutException),
        ):
            return True
        source = getattr(current, "source", None)
        next_error = source or current.__cause__ or current.__context__
        current = next_error if isinstance(next_error, BaseException) else None
    return False


class SDKQdrantFilteredReader:
    """Business reader that can issue only named-vector, mandatory-filter queries."""

    __slots__ = ("__client",)

    def __init__(self, client: AsyncQdrantClient) -> None:
        ensure_locked_qdrant_client()
        if type(client) is not AsyncQdrantClient:
            raise QdrantReadError(QdrantReadErrorCode.CONFIGURATION_INVALID)
        self.__client = client

    async def _query(
        self,
        *,
        query: list[float] | models.SparseVector,
        vector_name: str,
        mandatory_filter: MandatoryACLFilter,
        scope: RetrievalScope,
        limit: int,
    ) -> tuple[FilteredQdrantCandidate, ...]:
        if (
            type(vector_name) is not str
            or vector_name not in {"dense", "lexical"}
            or type(mandatory_filter) is not MandatoryACLFilter
            or type(scope) is not RetrievalScope
            or type(limit) is not int
            or limit != MAX_QDRANT_PREFETCH
        ):
            raise QdrantReadError(QdrantReadErrorCode.CONFIGURATION_INVALID)
        try:
            query_filter = compile_filtered_retrieval_filter(
                mandatory_filter,
                scope,
            )
            response = await self.__client.query_points(
                collection_name=ACTIVE_COLLECTION_ALIAS,
                query=query,
                using=vector_name,
                query_filter=query_filter,
                limit=limit,
                with_payload=models.PayloadSelectorInclude(
                    include=list(QDRANT_AUTHORIZATION_PAYLOAD_FIELDS)
                ),
                with_vectors=False,
                timeout=QDRANT_HTTP_TIMEOUT_SECONDS,
            )
        except QdrantReadError:
            raise
        except Exception as error:
            code = (
                QdrantReadErrorCode.TIMEOUT
                if _contains_timeout(error)
                else QdrantReadErrorCode.UNAVAILABLE
            )
            raise QdrantReadError(code) from None

        if type(response) is not HttpQueryResponse or type(response.points) is not list:
            raise QdrantReadError(QdrantReadErrorCode.RESPONSE_INVALID)
        if len(response.points) > limit:
            raise QdrantReadError(QdrantReadErrorCode.RESPONSE_INVALID)

        candidates: list[FilteredQdrantCandidate] = []
        try:
            for point in response.points:
                if (
                    type(point) is not ScoredPoint
                    or point.vector is not None
                    or type(point.payload) is not dict
                    or frozenset(point.payload)
                    != frozenset(QDRANT_AUTHORIZATION_PAYLOAD_FIELDS)
                ):
                    raise ValueError
                if type(point.id) is uuid.UUID:
                    point_id = str(point.id)
                elif type(point.id) is str:
                    point_id = point.id
                else:
                    raise ValueError
                candidates.append(
                    FilteredQdrantCandidate(
                        point_id=point_id,
                        score=point.score,
                        payload=QdrantCandidatePayload(**point.payload),
                    )
                )
        except Exception:
            raise QdrantReadError(QdrantReadErrorCode.RESPONSE_INVALID) from None
        chunk_uids = tuple(item.payload.chunk_uid for item in candidates)
        if len(chunk_uids) != len(set(chunk_uids)):
            raise QdrantReadError(QdrantReadErrorCode.RESPONSE_INVALID)
        return tuple(candidates)

    async def search_dense(
        self,
        *,
        vector: DenseVector,
        mandatory_filter: MandatoryACLFilter,
        scope: RetrievalScope,
        limit: int,
    ) -> tuple[FilteredQdrantCandidate, ...]:
        if type(vector) is not DenseVector:
            raise QdrantReadError(QdrantReadErrorCode.CONFIGURATION_INVALID)
        return await self._query(
            query=list(vector.values),
            vector_name="dense",
            mandatory_filter=mandatory_filter,
            scope=scope,
            limit=limit,
        )

    async def search_lexical(
        self,
        *,
        vector: SparseVectorPrimitive,
        mandatory_filter: MandatoryACLFilter,
        scope: RetrievalScope,
        limit: int,
    ) -> tuple[FilteredQdrantCandidate, ...]:
        if type(vector) is not SparseVectorPrimitive or not vector.indices:
            raise QdrantReadError(QdrantReadErrorCode.CONFIGURATION_INVALID)
        return await self._query(
            query=models.SparseVector(
                indices=list(vector.indices),
                values=list(vector.values),
            ),
            vector_name="lexical",
            mandatory_filter=mandatory_filter,
            scope=scope,
            limit=limit,
        )

    def __repr__(self) -> str:
        return "SDKQdrantFilteredReader(redacted)"


class QdrantAdminPort(Protocol):
    """Administrative-only SDK surface; never a business retrieval client."""

    def collection_exists(self, collection_name: str) -> bool:
        ...

    def get_collection(self, collection_name: str) -> models.CollectionInfo:
        ...

    def get_aliases(self) -> models.CollectionsAliasesResponse:
        ...

    def create_collection(self, spec: QdrantCollectionSpec) -> bool:
        ...

    def create_payload_index(
        self,
        collection_name: str,
        definition: PayloadIndexDefinition,
    ) -> None:
        ...


class SDKQdrantAdminClient:
    """Narrow administrative adapter around the reviewed SDK version."""

    __slots__ = ("__client",)

    def __init__(self, client: QdrantClient) -> None:
        ensure_locked_qdrant_client()
        if type(client) is not QdrantClient:
            raise QdrantBoundaryError("configuration_invalid")
        self.__client = client

    def collection_exists(self, collection_name: str) -> bool:
        return self.__client.collection_exists(collection_name=collection_name)

    def get_collection(self, collection_name: str) -> models.CollectionInfo:
        return self.__client.get_collection(collection_name=collection_name)

    def get_aliases(self) -> models.CollectionsAliasesResponse:
        return self.__client.get_aliases()

    def create_collection(self, spec: QdrantCollectionSpec) -> bool:
        return self.__client.create_collection(
            collection_name=spec.physical_name,
            vectors_config=spec.dense_vectors_config(),
            sparse_vectors_config=spec.sparse_vectors_config(),
            shard_number=1,
            replication_factor=1,
            on_disk_payload=False,
            quantization_config=None,
        )

    def create_payload_index(
        self,
        collection_name: str,
        definition: PayloadIndexDefinition,
    ) -> None:
        self.__client.create_payload_index(
            collection_name=collection_name,
            field_name=definition.field_name,
            field_schema=definition.schema,
            wait=True,
        )

    def __repr__(self) -> str:
        return "SDKQdrantAdminClient(redacted)"


def create_sdk_admin_client(
    *,
    endpoint: TrustedQdrantEndpoint,
    api_key: str | None,
) -> SDKQdrantAdminClient:
    """Build an HTTP admin client without making a request."""

    ensure_locked_qdrant_client()
    if type(endpoint) is not TrustedQdrantEndpoint:
        raise QdrantBoundaryError("configuration_invalid")
    if api_key is not None and (
        type(api_key) is not str
        or not api_key
        or any(ord(character) < 32 or ord(character) == 127 for character in api_key)
    ):
        raise QdrantBoundaryError("configuration_invalid")
    try:
        client = QdrantClient(
            url=endpoint.base_url,
            api_key=api_key,
            prefer_grpc=False,
            timeout=QDRANT_HTTP_TIMEOUT_SECONDS,
            # The constructor is an inert configuration boundary.  Runtime
            # capability is checked by explicit inspect/init calls, never by
            # an implicit version request during dependency injection.
            check_compatibility=False,
            cloud_inference=False,
        )
    except Exception:
        raise QdrantBoundaryError("configuration_invalid") from None
    return SDKQdrantAdminClient(client)


@dataclass(frozen=True, slots=True)
class CollectionInspection:
    collection_exists: bool
    alias_target: str | None
    missing_indexes: tuple[str, ...]

    @property
    def ready(self) -> bool:
        return self.collection_exists and not self.missing_indexes


def _safe_admin_call(callable_):
    try:
        return callable_()
    except QdrantBoundaryError:
        raise
    except Exception:
        raise QdrantBoundaryError("qdrant_unavailable") from None


def _expected_payload_schema() -> dict[str, models.PayloadSchemaType]:
    return {item.field_name: item.schema for item in PAYLOAD_INDEX_DEFINITIONS}


def _inspect_alias(
    admin: QdrantAdminPort,
    *,
    expected_alias_target: str | None,
) -> str | None:
    aliases = _safe_admin_call(admin.get_aliases)
    if type(aliases) is not models.CollectionsAliasesResponse:
        raise QdrantBoundaryError("response_invalid")
    targets = tuple(
        item.collection_name
        for item in aliases.aliases
        if item.alias_name == ACTIVE_COLLECTION_ALIAS
    )
    if len(targets) > 1:
        raise QdrantBoundaryError("alias_mismatch")
    actual = targets[0] if targets else None
    if actual != expected_alias_target:
        raise QdrantBoundaryError("alias_mismatch")
    return actual


def _validate_collection_info(
    info: models.CollectionInfo,
    spec: QdrantCollectionSpec,
) -> tuple[str, ...]:
    if type(info) is not models.CollectionInfo:
        raise QdrantBoundaryError("response_invalid")
    params = info.config.params
    expected_dense = spec.dense_vectors_config()
    expected_sparse = spec.sparse_vectors_config()
    if (
        type(params.vectors) is not dict
        or set(params.vectors) != set(expected_dense)
        or any(
            params.vectors[name].model_dump(mode="json", exclude_none=True)
            != expected_dense[name].model_dump(mode="json", exclude_none=True)
            for name in expected_dense
        )
        or type(params.sparse_vectors) is not dict
        or set(params.sparse_vectors) != set(expected_sparse)
        or any(
            params.sparse_vectors[name].model_dump(mode="json", exclude_none=True)
            != expected_sparse[name].model_dump(mode="json", exclude_none=True)
            for name in expected_sparse
        )
        or params.shard_number != 1
        or params.replication_factor != 1
        or params.on_disk_payload is not False
        or info.config.quantization_config is not None
    ):
        raise QdrantBoundaryError("collection_config_mismatch")

    expected = _expected_payload_schema()
    observed = {
        name: item.data_type
        for name, item in info.payload_schema.items()
    }
    if any(
        name not in expected or observed[name] != expected[name]
        for name in observed
    ):
        raise QdrantBoundaryError("payload_index_mismatch")
    return tuple(sorted(set(expected) - set(observed)))


def _validate_admin(admin: object) -> None:
    required = (
        "collection_exists",
        "get_collection",
        "get_aliases",
        "create_collection",
        "create_payload_index",
    )
    if any(not callable(getattr(admin, name, None)) for name in required):
        raise QdrantBoundaryError("configuration_invalid")


def inspect_collection(
    admin: QdrantAdminPort,
    spec: QdrantCollectionSpec,
    *,
    expected_alias_target: str | None,
) -> CollectionInspection:
    _validate_admin(admin)
    if type(spec) is not QdrantCollectionSpec:
        raise QdrantBoundaryError("configuration_invalid")
    if expected_alias_target is not None:
        try:
            parse_physical_collection_name(expected_alias_target)
        except Exception:
            raise QdrantBoundaryError("configuration_invalid") from None

    alias_target = _inspect_alias(
        admin,
        expected_alias_target=expected_alias_target,
    )
    exists = _safe_admin_call(
        lambda: admin.collection_exists(spec.physical_name)
    )
    if type(exists) is not bool:
        raise QdrantBoundaryError("response_invalid")
    if not exists:
        return CollectionInspection(
            collection_exists=False,
            alias_target=alias_target,
            missing_indexes=tuple(
                sorted(item.field_name for item in PAYLOAD_INDEX_DEFINITIONS)
            ),
        )
    info = _safe_admin_call(lambda: admin.get_collection(spec.physical_name))
    return CollectionInspection(
        collection_exists=True,
        alias_target=alias_target,
        missing_indexes=_validate_collection_info(info, spec),
    )


def initialize_collection(
    admin: QdrantAdminPort,
    spec: QdrantCollectionSpec,
    *,
    expected_alias_target: str | None,
) -> CollectionInspection:
    """Idempotently create the physical collection/indexes, never its alias."""

    before = inspect_collection(
        admin,
        spec,
        expected_alias_target=expected_alias_target,
    )
    if not before.collection_exists:
        created = _safe_admin_call(lambda: admin.create_collection(spec))
        if created is not True:
            raise QdrantBoundaryError("verification_failed")
        missing = tuple(item.field_name for item in PAYLOAD_INDEX_DEFINITIONS)
    else:
        missing = before.missing_indexes

    by_name = {item.field_name: item for item in PAYLOAD_INDEX_DEFINITIONS}
    for field_name in missing:
        _safe_admin_call(
            lambda definition=by_name[field_name]: admin.create_payload_index(
                spec.physical_name,
                definition,
            )
        )

    after = inspect_collection(
        admin,
        spec,
        expected_alias_target=expected_alias_target,
    )
    if not after.ready:
        raise QdrantBoundaryError("verification_failed")
    return after


__all__ = [
    "BOOL_INDEX_FIELDS",
    "CollectionInspection",
    "DATETIME_INDEX_FIELDS",
    "INTEGER_INDEX_FIELDS",
    "KEYWORD_INDEX_FIELDS",
    "PAYLOAD_INDEX_DEFINITIONS",
    "PayloadIndexDefinition",
    "QDRANT_CLIENT_LICENSE",
    "QDRANT_CLIENT_VERSION",
    "QDRANT_CLIENT_WHEEL_SHA256",
    "QdrantAdminPort",
    "QdrantBoundaryError",
    "QdrantCollectionSpec",
    "SDKQdrantAdminClient",
    "SDKQdrantFilteredReader",
    "TrustedQdrantEndpoint",
    "build_collection_spec",
    "compile_filtered_retrieval_filter",
    "compile_mandatory_acl_filter",
    "create_sdk_admin_client",
    "ensure_locked_qdrant_client",
    "initialize_collection",
    "inspect_collection",
    "serialized_filtered_retrieval_filter",
    "serialized_filter_payload",
]
