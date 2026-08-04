"""Provider-neutral Gateway, official SDK adapters, and deterministic seams."""

from apps.ai_orchestration.gateway.anthropic import AnthropicAdapter
from apps.ai_orchestration.gateway.artifacts import InMemoryArtifactStore
from apps.ai_orchestration.gateway.base import (
    ProviderAdapter,
    ProviderCapabilities,
    ProviderDiagnosticCode,
    ProviderLookup,
    ProviderOutcome,
    ProviderRequest,
    ProviderResponse,
    ProviderTransportFailure,
)
from apps.ai_orchestration.gateway.fake import DeterministicFakeProvider
from apps.ai_orchestration.gateway.internal_gpt import InternalGPTAdapter
from apps.ai_orchestration.gateway.router import (
    GatewayGenerateRequest,
    GatewayResult,
    GenerationParameters,
    ProviderNeutralGateway,
    SchemaRepairPlan,
)
from apps.ai_orchestration.gateway.structured import (
    OutputSchema,
    StructuredOutput,
    StructuredOutputError,
)
from apps.ai_orchestration.gateway.sdk_common import (
    TrustedProviderEndpoint,
    build_provider_registry,
)

__all__ = [
    "AnthropicAdapter",
    "DeterministicFakeProvider",
    "GatewayGenerateRequest",
    "GatewayResult",
    "GenerationParameters",
    "InMemoryArtifactStore",
    "InternalGPTAdapter",
    "OutputSchema",
    "ProviderAdapter",
    "ProviderCapabilities",
    "ProviderDiagnosticCode",
    "ProviderLookup",
    "ProviderNeutralGateway",
    "ProviderOutcome",
    "ProviderRequest",
    "ProviderResponse",
    "ProviderTransportFailure",
    "SchemaRepairPlan",
    "StructuredOutput",
    "StructuredOutputError",
    "TrustedProviderEndpoint",
    "build_provider_registry",
]
