"""Safe Celery entry points for knowledge ingestion."""

from __future__ import annotations

from celery import shared_task

from apps.knowledge.ingestion.worker import run_production_ingestion_job


@shared_task(
    name="knowledge.process_ingestion",
    ignore_result=True,
    store_errors_even_if_ignored=False,
)
def process_knowledge_ingestion(job_uid: str, expected_version: int, worker_id: str) -> None:
    """Process one Job; task arguments intentionally contain no content or lease."""

    run_production_ingestion_job(
        job_uid=job_uid,
        expected_version=expected_version,
        worker_id=worker_id,
    )


__all__ = ["process_knowledge_ingestion"]
