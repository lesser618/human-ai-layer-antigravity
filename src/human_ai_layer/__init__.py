"""human-ai-layer: domain-agnostic Human-AI abstraction layer and ambient daemon."""

__version__ = "0.1.0"

from .protocol import (
    AgencyLevel,
    AmbientEvent,
    CognitiveDelta,
    CommonGroundSnapshot,
    DeliveryChannel,
    IntentSignal,
    ModelRequest,
    ModelResponse,
    ModelStreamChunk,
    PrivacyTier,
)

__all__ = [
    "__version__",
    "AgencyLevel",
    "AmbientEvent",
    "CognitiveDelta",
    "CommonGroundSnapshot",
    "DeliveryChannel",
    "IntentSignal",
    "ModelRequest",
    "ModelResponse",
    "ModelStreamChunk",
    "PrivacyTier",
]
