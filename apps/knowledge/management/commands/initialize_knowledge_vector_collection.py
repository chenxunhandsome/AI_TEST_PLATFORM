"""Dry-run-first initialization/check command for the WP-202 collection."""

from __future__ import annotations

import os
import re

from django.core.management.base import BaseCommand, CommandError

from apps.knowledge.retrieval.contracts import (
    DenseVectorCompatibility,
    QdrantCollectionCompatibility,
    SparseVectorCompatibility,
    VectorStorageCompatibility,
)
from apps.knowledge.retrieval.qdrant import (
    PAYLOAD_INDEX_DEFINITIONS,
    QdrantBoundaryError,
    TrustedQdrantEndpoint,
    build_collection_spec,
    create_sdk_admin_client,
    initialize_collection,
    inspect_collection,
)


QDRANT_URL_ENV = "TESTHUB_AI_QDRANT_URL"
QDRANT_API_KEY_ENV = "TESTHUB_AI_QDRANT_API_KEY"
_SAFE_AUDIT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$", re.ASCII)


class Command(BaseCommand):
    help = (
        "Dry-run, check, or initialize one exact WP-202 physical Qdrant "
        "collection without creating or changing aliases."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--model-fingerprint", required=True)
        parser.add_argument("--idf-snapshot-sha256", required=True)
        parser.add_argument("--build-number", required=True, type=int)
        parser.add_argument("--expected-compatibility-hash", required=True)
        parser.add_argument(
            "--expected-alias-target",
            required=True,
            help="Use 'absent' or an exact WP-202 physical collection name.",
        )
        parser.add_argument("--allowed-host", action="append", default=[])
        parser.add_argument("--check", action="store_true")
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--actor")
        parser.add_argument("--reason")

    @staticmethod
    def _safe_audit_value(value: object) -> bool:
        return type(value) is str and _SAFE_AUDIT_RE.fullmatch(value) is not None

    @staticmethod
    def _expected_alias_target(value: object) -> str | None:
        if value == "absent":
            return None
        if type(value) is not str:
            raise CommandError("configuration_invalid")
        return value

    @staticmethod
    def _build_spec(options):
        try:
            compatibility = QdrantCollectionCompatibility(
                dense=DenseVectorCompatibility(
                    model_fingerprint=options["model_fingerprint"],
                ),
                sparse=SparseVectorCompatibility(
                    idf_snapshot_sha256=options["idf_snapshot_sha256"],
                ),
                storage=VectorStorageCompatibility(),
            )
            spec = build_collection_spec(
                compatibility,
                build_number=options["build_number"],
            )
        except Exception:
            raise CommandError("configuration_invalid") from None
        if spec.compatibility_hash != options["expected_compatibility_hash"]:
            raise CommandError("compatibility_hash_mismatch")
        return spec

    @staticmethod
    def _live_admin(allowed_hosts: tuple[str, ...]):
        endpoint_value = os.environ.get(QDRANT_URL_ENV)
        if not endpoint_value:
            raise CommandError("qdrant_endpoint_unavailable")
        api_key = os.environ.get(QDRANT_API_KEY_ENV)
        try:
            endpoint = TrustedQdrantEndpoint(
                base_url=endpoint_value,
                allowed_hosts=allowed_hosts,
            )
            return create_sdk_admin_client(endpoint=endpoint, api_key=api_key)
        except QdrantBoundaryError as exc:
            raise CommandError(exc.code) from None

    def handle(self, *args, **options):
        if options["check"] and options["apply"]:
            raise CommandError("mode_conflict")
        spec = self._build_spec(options)
        expected_alias_target = self._expected_alias_target(
            options["expected_alias_target"]
        )
        allowed_hosts = options["allowed_host"]
        if type(allowed_hosts) is not list or any(
            type(item) is not str for item in allowed_hosts
        ):
            raise CommandError("configuration_invalid")

        if not options["check"] and not options["apply"]:
            self.stdout.write(
                "result=dry_run "
                f"physical_collection={spec.physical_name} "
                f"compatibility_hash={spec.compatibility_hash} "
                f"payload_index_count={len(PAYLOAD_INDEX_DEFINITIONS)} "
                "alias_mutations=0"
            )
            return

        if options["apply"] and (
            not self._safe_audit_value(options["actor"])
            or not self._safe_audit_value(options["reason"])
        ):
            raise CommandError("apply_requires_safe_actor_and_reason")

        admin = self._live_admin(tuple(sorted(set(allowed_hosts))))
        try:
            if options["check"]:
                inspection = inspect_collection(
                    admin,
                    spec,
                    expected_alias_target=expected_alias_target,
                )
                if not inspection.ready:
                    raise CommandError("collection_not_ready")
                result = "check_ready"
            else:
                inspection = initialize_collection(
                    admin,
                    spec,
                    expected_alias_target=expected_alias_target,
                )
                result = "applied"
        except QdrantBoundaryError as exc:
            raise CommandError(exc.code) from None

        self.stdout.write(
            f"result={result} "
            f"physical_collection={spec.physical_name} "
            f"compatibility_hash={spec.compatibility_hash} "
            f"payload_index_count={len(PAYLOAD_INDEX_DEFINITIONS)} "
            f"missing_index_count={len(inspection.missing_indexes)} "
            "alias_mutations=0"
        )
