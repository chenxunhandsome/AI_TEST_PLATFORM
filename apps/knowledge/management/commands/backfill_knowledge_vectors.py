"""Dry-run-first MySQL-authoritative WP-202 vector backfill command."""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from apps.knowledge.retrieval.rollout import (
    VectorRolloutController,
    VectorRolloutError,
    VectorRolloutOperation,
    VectorRolloutRequest,
    resolve_vector_rollout_port,
)


class Command(BaseCommand):
    help = (
        "Plan or apply a resumable MySQL-authoritative vector backfill. "
        "The default mode is offline dry-run and performs no provider call."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument("--target-collection", required=True)
        parser.add_argument("--expected-compatibility-hash", required=True)
        parser.add_argument("--expected-alias-target", required=True)
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--actor")
        parser.add_argument("--reason")

    def handle(self, *args, **options):
        try:
            request = VectorRolloutRequest(
                operation=VectorRolloutOperation.BACKFILL,
                target_collection=options["target_collection"],
                expected_compatibility_hash=options["expected_compatibility_hash"],
                expected_alias_target=options["expected_alias_target"],
                apply=options["apply"],
                actor=options["actor"],
                reason=options["reason"],
            )
            port = resolve_vector_rollout_port() if request.apply else None
            result = VectorRolloutController().execute(request, port=port)
        except VectorRolloutError as exc:
            raise CommandError(exc.code) from None
        self.stdout.write(
            f"result={'applied' if result.applied else 'dry_run'} "
            f"operation={result.operation.value} "
            f"target_collection={result.target_collection} "
            f"compatibility_hash={result.compatibility_hash} "
            f"alias_mutations={result.alias_mutations}"
        )
