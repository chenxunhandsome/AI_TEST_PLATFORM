"""Operator command for exact-object WP-201 retention cleanup."""

from __future__ import annotations

import re

from django.core.management.base import BaseCommand, CommandError
from django.utils.dateparse import parse_datetime

from apps.knowledge.ingestion.retention import (
    RetentionObjectKind,
    RetentionStorageError,
    RetentionValidationError,
    execute_retention_cleanup,
    plan_retention_cleanup,
)


_APPROVAL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$", re.ASCII)


class Command(BaseCommand):
    help = "Dry-run or execute one exact WP-201 retention cleanup candidate."

    def add_arguments(self, parser) -> None:
        parser.add_argument("--job-uid", required=True)
        parser.add_argument(
            "--kind",
            required=True,
            choices=tuple(item.value for item in RetentionObjectKind),
        )
        parser.add_argument("--cutoff", required=True)
        parser.add_argument("--expected-job-version", type=int)
        parser.add_argument("--approval-ref")
        parser.add_argument("--legal-hold-cleared", action="store_true")
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--database", default="default")

    @staticmethod
    def _cutoff(value: str):
        parsed = parse_datetime(value) if type(value) is str else None
        if parsed is None or parsed.utcoffset() is None:
            raise CommandError("cutoff must be an explicit timezone-aware timestamp")
        return parsed

    def handle(self, *args, **options):
        cutoff = self._cutoff(options["cutoff"])
        kind = RetentionObjectKind(options["kind"])
        try:
            candidate = plan_retention_cleanup(
                job_uid=options["job_uid"],
                object_kind=kind,
                cutoff=cutoff,
                using=options["database"],
            )
        except RetentionValidationError:
            raise CommandError("retention candidate is not eligible") from None

        if not options["apply"]:
            self.stdout.write(
                "result=eligible "
                f"job_uid={candidate.job_uid} "
                f"job_version={candidate.job_version} "
                f"kind={candidate.object_kind.value}"
            )
            return

        approval_ref = options["approval_ref"]
        if (
            options["expected_job_version"] is None
            or not options["legal_hold_cleared"]
            or type(approval_ref) is not str
            or _APPROVAL_RE.fullmatch(approval_ref) is None
        ):
            raise CommandError(
                "apply requires expected version, legal-hold clearance, and a safe approval reference"
            )
        try:
            receipt = execute_retention_cleanup(
                job_uid=candidate.job_uid,
                object_kind=kind,
                cutoff=cutoff,
                expected_job_version=options["expected_job_version"],
                using=options["database"],
            )
        except RetentionValidationError:
            raise CommandError("retention candidate changed or is not eligible") from None
        except RetentionStorageError:
            raise CommandError("retention storage cleanup failed") from None
        self.stdout.write(
            f"result={receipt.result_code} "
            f"job_uid={receipt.job_uid} "
            f"job_version={receipt.job_version} "
            f"kind={receipt.object_kind.value}"
        )
