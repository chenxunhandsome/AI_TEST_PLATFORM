"""Safe validation and immutable-record primitives for WP-201 models."""

from __future__ import annotations

import hashlib
import re
import unicodedata
import uuid
from collections.abc import Iterable, Sequence
from urllib.parse import urlsplit, urlunsplit

from django.core.exceptions import ValidationError
from django.db import models
from pydantic import ValidationError as PydanticValidationError

from apps.core.identifiers import UUID7ValidationError, parse_uuid7
from apps.knowledge.artifacts.manifest import ArtifactManifest, ArtifactType
from apps.knowledge.contracts import (
    ACLPrincipalRule,
    ACLSnapshot,
    BlockAttributes,
    CanonicalJSONError,
    IngestionCheckpoint,
    IngestionStage,
    IngestionStats,
    KnowledgeContractValidationError,
    Locator,
    MAX_ATTRIBUTES_JSON_BYTES,
    MAX_CANONICAL_JSON_BYTES,
    MAX_LOCATOR_JSON_BYTES,
    ProcessingProfile,
    canonical_json_bytes,
)


DIGEST_PATTERN = r"^[0-9a-f]{64}$"
IDENTIFIER_PATTERN = r"^[a-z][a-z0-9_.-]{0,63}$"
SOURCE_KEY_PATTERN = r"^[a-z0-9][a-z0-9._:-]{0,254}$"
CURSOR_SCHEMA_PATTERN = (
    r"^[a-z][a-z0-9_.-]{0,47}(?:/[0-9]+(?:\.[0-9]+){1,3})?$"
)
_DIGEST_RE = re.compile(DIGEST_PATTERN, re.ASCII)
_IDENTIFIER_RE = re.compile(IDENTIFIER_PATTERN, re.ASCII)
_SOURCE_KEY_RE = re.compile(SOURCE_KEY_PATTERN, re.ASCII)
_CURSOR_SCHEMA_RE = re.compile(CURSOR_SCHEMA_PATTERN, re.ASCII)
_SENSITIVE_KEYS = frozenset(
    {
        "api_key",
        "authorization",
        "body",
        "cookie",
        "credential",
        "credentials",
        "idempotency_key",
        "local_path",
        "password",
        "path",
        "request_body",
        "secret",
        "secret_ref",
        "secret_ref_uid",
        "storage_key",
        "token",
    }
)


def fixed_validation_error(
    field: str,
    message: str,
    code: str = "invalid",
) -> ValidationError:
    return ValidationError({field: ValidationError(message, code=code)})


def include_update_fields(kwargs: dict[str, object], *field_names: str) -> None:
    update_fields = kwargs.get("update_fields")
    if update_fields is None:
        return
    kwargs["update_fields"] = tuple(dict.fromkeys([*update_fields, *field_names]))


def parse_uuid7_field(value: object, field: str, label: str) -> uuid.UUID:
    try:
        return parse_uuid7(value)  # type: ignore[arg-type]
    except (TypeError, UUID7ValidationError, ValueError):
        raise fixed_validation_error(field, f"{label} must be a UUIDv7.") from None


def parse_uuid4_field(value: object, field: str, label: str) -> uuid.UUID:
    if type(value) is uuid.UUID:
        parsed = value
    elif type(value) is str:
        try:
            parsed = uuid.UUID(value)
        except ValueError:
            raise fixed_validation_error(field, f"{label} must be a UUIDv4.") from None
        if str(parsed) != value:
            raise fixed_validation_error(field, f"{label} must be a UUIDv4.")
    else:
        raise fixed_validation_error(field, f"{label} must be a UUIDv4.")
    if parsed.version != 4:
        raise fixed_validation_error(field, f"{label} must be a UUIDv4.")
    return parsed


def validate_digest(value: object, field: str, *, nullable: bool = False) -> str | None:
    if value is None and nullable:
        return None
    if type(value) is str and _DIGEST_RE.fullmatch(value) is not None:
        return value
    raise fixed_validation_error(field, "Digest value is invalid.")


def validate_identifier(
    value: object,
    field: str,
    *,
    nullable: bool = False,
) -> str | None:
    if value is None and nullable:
        return None
    if type(value) is str and _IDENTIFIER_RE.fullmatch(value) is not None:
        return value
    raise fixed_validation_error(field, "Safe identifier is invalid.")


def validate_source_key(value: object) -> str:
    if type(value) is not str:
        raise fixed_validation_error("source_key", "Source key is invalid.")
    normalized = unicodedata.normalize("NFC", value)
    if normalized != value or _SOURCE_KEY_RE.fullmatch(normalized) is None:
        raise fixed_validation_error("source_key", "Source key is invalid.")
    return normalized


def validate_cursor_schema(value: object) -> str:
    if type(value) is str and _CURSOR_SCHEMA_RE.fullmatch(value) is not None:
        return value
    raise fixed_validation_error("cursor_schema_version", "Cursor schema is invalid.")


def validate_safe_text(
    value: object,
    field: str,
    *,
    max_bytes: int,
    allow_empty: bool = False,
) -> str:
    if type(value) is not str:
        raise fixed_validation_error(field, "Safe text value is invalid.")
    normalized = unicodedata.normalize("NFC", value)
    try:
        encoded = normalized.encode("utf-8")
    except UnicodeEncodeError:
        raise fixed_validation_error(field, "Safe text value is invalid.") from None
    if (not normalized and not allow_empty) or len(encoded) > max_bytes:
        raise fixed_validation_error(field, "Safe text value is invalid.")
    if any(unicodedata.category(character) in {"Cc", "Cf", "Cs"} for character in normalized):
        raise fixed_validation_error(field, "Safe text value is invalid.")
    return normalized


def validate_content_text(value: object, field: str, *, max_bytes: int) -> str:
    if type(value) is not str:
        raise fixed_validation_error(field, "Content text is invalid.")
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError:
        raise fixed_validation_error(field, "Content text is invalid.") from None
    if not value or len(encoded) > max_bytes or "\x00" in value:
        raise fixed_validation_error(field, "Content text is invalid.")
    if any(unicodedata.category(character) == "Cs" for character in value):
        raise fixed_validation_error(field, "Content text is invalid.")
    return value


def sanitize_display_filename(value: object) -> str:
    if type(value) is not str:
        raise fixed_validation_error("display_filename", "Display filename is invalid.")
    basename = unicodedata.normalize("NFC", value.replace("\\", "/").rsplit("/", 1)[-1])
    basename = "".join(
        character
        for character in basename
        if character not in "/\\"
        and unicodedata.category(character) not in {"Cc", "Cf", "Cs"}
    ).strip()
    if not basename:
        raise fixed_validation_error("display_filename", "Display filename is invalid.")
    while len(basename.encode("utf-8")) > 255:
        basename = basename[:-1]
    if not basename:
        raise fixed_validation_error("display_filename", "Display filename is invalid.")
    return basename


def canonical_safe_url(value: object, field: str) -> str | None:
    if value is None or value == "":
        return None
    if type(value) is not str or len(value.encode("utf-8")) > 2_048:
        raise fixed_validation_error(field, "URL value is invalid.")
    if any(unicodedata.category(character) in {"Cc", "Cf", "Cs"} for character in value):
        raise fixed_validation_error(field, "URL value is invalid.")
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except (UnicodeError, ValueError):
        raise fixed_validation_error(field, "URL value is invalid.") from None
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or "\\" in value
    ):
        raise fixed_validation_error(field, "URL value is invalid.")
    host = parsed.hostname.encode("idna").decode("ascii").lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = host if port is None else f"{host}:{port}"
    canonical = urlunsplit((parsed.scheme.lower(), netloc, parsed.path or "", parsed.query, ""))
    if len(canonical.encode("utf-8")) > 2_048:
        raise fixed_validation_error(field, "URL value is invalid.")
    return canonical


def _normalized_key(value: str) -> str:
    return re.sub(r"[-\s]+", "_", unicodedata.normalize("NFKC", value).lower()).strip("_")


def _scan_safe_json(value: object) -> None:
    if type(value) is dict:
        for key, item in value.items():
            if _normalized_key(key) in _SENSITIVE_KEYS:
                raise KnowledgeContractValidationError("JSON metadata contains a forbidden key.")
            _scan_safe_json(item)
    elif type(value) is list:
        for item in value:
            _scan_safe_json(item)
    elif type(value) is str:
        try:
            parsed = urlsplit(value)
        except ValueError:
            return
        if parsed.username is not None or parsed.password is not None:
            raise KnowledgeContractValidationError("JSON metadata contains a credential URL.")


def validate_safe_json(
    value: object,
    field: str,
    *,
    max_bytes: int = MAX_CANONICAL_JSON_BYTES,
    require_object: bool = True,
) -> dict[str, object] | list[object]:
    try:
        canonical_json_bytes(value, max_bytes=max_bytes)
        if require_object and type(value) is not dict:
            raise KnowledgeContractValidationError("JSON metadata must be an object.")
        _scan_safe_json(value)
    except (CanonicalJSONError, KnowledgeContractValidationError, TypeError, ValueError):
        raise fixed_validation_error(field, "JSON metadata is invalid.") from None
    return value  # type: ignore[return-value]


def _validate_contract(
    value: object,
    field: str,
    contract_type,
    *,
    max_bytes: int,
):
    try:
        canonical_json_bytes(value, max_bytes=max_bytes)
        contract = contract_type.model_validate(value)
        return contract.model_dump(mode="json")
    except (
        CanonicalJSONError,
        KnowledgeContractValidationError,
        PydanticValidationError,
        TypeError,
        ValueError,
    ):
        raise fixed_validation_error(field, "Contract value is invalid.") from None


def validate_processing_profile(value: object) -> tuple[dict[str, object], str]:
    payload = _validate_contract(
        value,
        "processing_profile",
        ProcessingProfile,
        max_bytes=MAX_CANONICAL_JSON_BYTES,
    )
    contract = ProcessingProfile.model_validate(payload)
    return payload, contract.canonical_hash


def validate_acl_snapshot(value: object) -> tuple[dict[str, object], str, str]:
    try:
        canonical_json_bytes(value, max_bytes=MAX_CANONICAL_JSON_BYTES)
        if type(value) is not dict or type(value.get("entries")) is not list:
            raise KnowledgeContractValidationError("ACL payload is invalid.")
        entries = tuple(
            ACLPrincipalRule.model_validate(item)
            for item in value["entries"]
            if type(item) is dict
        )
        if len(entries) != len(value["entries"]):
            raise KnowledgeContractValidationError("ACL payload is invalid.")
        contract = ACLSnapshot(
            schema_version=value.get("schema_version"),
            mode=value.get("mode"),
            entries=entries,
        )
        payload = contract.model_dump(mode="json")
        return payload, contract.canonical_hash, contract.mode.value
    except (
        CanonicalJSONError,
        KnowledgeContractValidationError,
        PydanticValidationError,
        TypeError,
        ValueError,
    ):
        raise fixed_validation_error("acl_snapshot", "ACL snapshot is invalid.") from None


def validate_locator(value: object) -> dict[str, object]:
    return _validate_contract(
        value,
        "locator",
        Locator,
        max_bytes=MAX_LOCATOR_JSON_BYTES,
    )


def validate_block_attributes(value: object) -> dict[str, object]:
    try:
        canonical_json_bytes(value, max_bytes=MAX_ATTRIBUTES_JSON_BYTES)
        if type(value) is not dict or type(value.get("table_header_sha256s")) is not list:
            raise KnowledgeContractValidationError("Block attributes are invalid.")
        contract = BlockAttributes(
            **{
                **value,
                "table_header_sha256s": tuple(value["table_header_sha256s"]),
            }
        )
        return contract.model_dump(mode="json")
    except (
        CanonicalJSONError,
        KnowledgeContractValidationError,
        PydanticValidationError,
        TypeError,
        ValueError,
    ):
        raise fixed_validation_error("attributes", "Block attributes are invalid.") from None


def validate_checkpoint(value: object) -> tuple[dict[str, object], str, str, int]:
    payload = _validate_contract(
        value,
        "checkpoint",
        IngestionCheckpoint,
        max_bytes=MAX_CANONICAL_JSON_BYTES,
    )
    contract = IngestionCheckpoint.model_validate(payload)
    return payload, contract.canonical_hash, contract.stage.value, contract.expected_version


def validate_stats(value: object) -> tuple[dict[str, object], str]:
    payload = _validate_contract(
        value,
        "stats",
        IngestionStats,
        max_bytes=MAX_CANONICAL_JSON_BYTES,
    )
    contract = IngestionStats.model_validate(payload)
    return payload, contract.canonical_hash


def default_scope_config() -> dict[str, object]:
    return {}


def default_sync_policy() -> dict[str, object]:
    return {}


def default_acl_snapshot() -> dict[str, object]:
    return ACLSnapshot(mode="project", entries=()).model_dump(mode="json")


def default_checkpoint() -> dict[str, object]:
    return IngestionCheckpoint(stage=IngestionStage.RECEIVED).model_dump(mode="json")


def default_block_attributes() -> dict[str, object]:
    return BlockAttributes().model_dump(mode="json")


def default_stats() -> dict[str, object]:
    return IngestionStats().model_dump(mode="json")


def validate_manifest(
    value: object,
    field: str,
    *,
    project_uid: object,
    artifact_type: ArtifactType,
    sha256: str | None = None,
    size_bytes: int | None = None,
) -> dict[str, object] | None:
    if value is None:
        return None
    try:
        canonical_json_bytes(value, max_bytes=MAX_CANONICAL_JSON_BYTES)
        manifest = ArtifactManifest.model_validate(value)
        expected_project = parse_uuid7(project_uid)  # type: ignore[arg-type]
        if manifest.project_uid != expected_project or manifest.artifact_type is not artifact_type:
            raise ValueError("Manifest ownership is invalid.")
        if sha256 is not None and manifest.sha256 != sha256:
            raise ValueError("Manifest digest is invalid.")
        if size_bytes is not None and manifest.size_bytes != size_bytes:
            raise ValueError("Manifest size is invalid.")
        return manifest.model_dump(mode="json")
    except (
        CanonicalJSONError,
        PydanticValidationError,
        TypeError,
        UUID7ValidationError,
        ValueError,
    ):
        raise fixed_validation_error(field, "Artifact manifest is invalid.") from None


def compute_source_config_hash(
    *,
    source_type: str,
    base_url: str | None,
    scope_config: dict[str, object],
    sync_policy: dict[str, object],
) -> str:
    payload = {
        "schema_version": "knowledge-source-config/1.0",
        "source_type": source_type,
        "base_url_or_null": base_url,
        "scope_config": scope_config,
        "sync_policy": sync_policy,
    }
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


def compute_utf8_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _model_protected_names(model: type[models.Model]) -> frozenset[str]:
    protected = set(getattr(model, "_IMMUTABLE_IDENTITY_FIELDS", ()))
    protected.update(getattr(model, "_BULK_PROTECTED_FIELDS", ()))
    protected.add(model._meta.pk.name)
    protected.add(model._meta.pk.attname)
    for field in model._meta.concrete_fields:
        if field.name in protected or field.attname in protected:
            protected.add(field.name)
            protected.add(field.attname)
    return frozenset(protected)


class ImmutableIdentityQuerySet(models.QuerySet):
    def _reject_protected_fields(self, fields: Iterable[str]) -> None:
        if _model_protected_names(self.model).intersection(fields):
            raise fixed_validation_error(
                getattr(self.model, "_IMMUTABLE_ERROR_FIELD", "uid"),
                "Knowledge identity cannot be changed by bulk operation.",
                "immutable",
            )

    def update(self, **kwargs):
        self._reject_protected_fields(kwargs)
        return super().update(**kwargs)

    def bulk_update(self, objs, fields, batch_size=None):
        self._reject_protected_fields(fields)
        return super().bulk_update(objs, fields, batch_size=batch_size)


class ImmutableRecordQuerySet(ImmutableIdentityQuerySet):
    def update(self, **kwargs):
        raise fixed_validation_error("uid", "Knowledge record is immutable.", "immutable")

    def bulk_update(self, objs, fields, batch_size=None):
        raise fixed_validation_error("uid", "Knowledge record is immutable.", "immutable")

    def delete(self):
        raise fixed_validation_error("uid", "Knowledge record is immutable.", "immutable")


class ImmutableIdentityManager(models.Manager.from_queryset(ImmutableIdentityQuerySet)):
    pass


class ImmutableRecordManager(models.Manager.from_queryset(ImmutableRecordQuerySet)):
    pass


class ImmutableIdentityMixin(models.Model):
    _IMMUTABLE_IDENTITY_FIELDS: Sequence[str] = ()
    _BULK_PROTECTED_FIELDS: Sequence[str] = ()
    _STRICT_INTEGER_FIELDS: Sequence[str] = ()
    _STRICT_BOOLEAN_FIELDS: Sequence[str] = ()
    _IMMUTABLE_ERROR_FIELD = "uid"

    class Meta:
        abstract = True

    def clean_fields(self, exclude=None):
        excluded = frozenset(exclude or ())
        for field_name in self._STRICT_INTEGER_FIELDS:
            if field_name in excluded:
                continue
            value = getattr(self, field_name)
            if value is not None and type(value) is not int:
                raise fixed_validation_error(field_name, "Integer value is invalid.")
        for field_name in self._STRICT_BOOLEAN_FIELDS:
            if field_name in excluded:
                continue
            value = getattr(self, field_name)
            if value is not None and type(value) is not bool:
                raise fixed_validation_error(field_name, "Boolean value is invalid.")
        return super().clean_fields(exclude=exclude)

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        instance._persisted_pk = instance.pk
        return instance

    def persisted_values(self, *field_names: str, using: str | None = None):
        if self._state.adding:
            return None
        database = using or self._state.db
        persisted_pk = getattr(self, "_persisted_pk", self.pk)
        return (
            type(self).objects.using(database)
            .filter(pk=persisted_pk)
            .values(*field_names)
            .first()
        )

    def validate_persisted_identity(self, *, using: str | None = None) -> None:
        if self._state.adding:
            return
        fields = tuple(
            dict.fromkeys([self._meta.pk.attname, *self._IMMUTABLE_IDENTITY_FIELDS])
        )
        persisted = self.persisted_values(*fields, using=using)
        if persisted is None:
            return
        if self.pk != persisted[self._meta.pk.attname] or any(
            getattr(self, field_name) != persisted[field_name]
            for field_name in self._IMMUTABLE_IDENTITY_FIELDS
        ):
            raise fixed_validation_error(
                self._IMMUTABLE_ERROR_FIELD,
                "Knowledge identity is immutable.",
                "immutable",
            )

    def remember_persisted_identity(self) -> None:
        self._persisted_pk = self.pk


__all__ = [
    "CURSOR_SCHEMA_PATTERN",
    "DIGEST_PATTERN",
    "IDENTIFIER_PATTERN",
    "SOURCE_KEY_PATTERN",
    "ImmutableIdentityManager",
    "ImmutableIdentityMixin",
    "ImmutableRecordManager",
    "canonical_safe_url",
    "compute_source_config_hash",
    "compute_utf8_hash",
    "default_acl_snapshot",
    "default_block_attributes",
    "default_checkpoint",
    "default_scope_config",
    "default_stats",
    "default_sync_policy",
    "fixed_validation_error",
    "include_update_fields",
    "parse_uuid4_field",
    "parse_uuid7_field",
    "sanitize_display_filename",
    "validate_acl_snapshot",
    "validate_block_attributes",
    "validate_checkpoint",
    "validate_content_text",
    "validate_cursor_schema",
    "validate_digest",
    "validate_identifier",
    "validate_locator",
    "validate_manifest",
    "validate_processing_profile",
    "validate_safe_json",
    "validate_safe_text",
    "validate_source_key",
    "validate_stats",
]
