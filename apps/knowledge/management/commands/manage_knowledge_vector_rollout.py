"""Dry-run-first shadow/cutover/rollback/retire command for WP-202."""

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
        "Plan or apply one closed WP-202 rollout operation. The default mode "
        "is offline dry-run and cannot mutate an alias or collection."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "operation",
            choices=("shadow", "cutover", "rollback", "retire"),
        )
        parser.add_argument("--target-collection", required=True)
        parser.add_argument("--expected-compatibility-hash", required=True)
        parser.add_argument("--expected-alias-target", required=True)
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--actor")
        parser.add_argument("--reason")

    def handle(self, *args, **options):
        try:
            request = VectorRolloutRequest(
                operation=VectorRolloutOperation.parse(options["operation"]),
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
