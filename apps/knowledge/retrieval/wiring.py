"""Explicit flag-gated wiring for WP-202 projection handlers.

Importing this module never creates a provider, registers a handler, or reads
credentials.  Callers must supply the already constructed registry and
handlers after application startup has established the configuration scope.
"""

from __future__ import annotations

from django.core.exceptions import ImproperlyConfigured

from apps.knowledge.projections.qdrant import (
    ArtifactProjectionChangedHandler,
    ExactQdrantPointDeleteHandler,
    RevisionChunksReadyProjectionHandler,
    register_qdrant_projection_handlers,
)
from apps.knowledge.projections.registry import ProjectionHandlerRegistry
from backend.feature_flags import qdrant_projection_write_enabled


def register_qdrant_projection_handlers_if_enabled(
    *,
    registry: ProjectionHandlerRegistry,
    revision_handler: RevisionChunksReadyProjectionHandler,
    artifact_handler: ArtifactProjectionChangedHandler,
    delete_handler: ExactQdrantPointDeleteHandler,
    settings_obj=None,
) -> bool:
    """Register the three Qdrant handlers only when both write latches allow it.

    Invalid configuration fails closed.  Returning ``False`` is intentional:
    the dispatcher then has no matching handler and leaves the Outbox event
    pending for a later, explicitly enabled worker.
    """

    try:
        enabled = qdrant_projection_write_enabled(settings_obj)
    except ImproperlyConfigured:
        return False
    if not enabled:
        return False
    register_qdrant_projection_handlers(
        registry=registry,
        revision_handler=revision_handler,
        artifact_handler=artifact_handler,
        delete_handler=delete_handler,
    )
    return True


__all__ = ["register_qdrant_projection_handlers_if_enabled"]
