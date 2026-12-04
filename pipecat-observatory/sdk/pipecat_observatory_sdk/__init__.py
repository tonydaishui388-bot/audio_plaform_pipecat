"""Non-blocking Pipecat observability client."""

from .observer import ObservatoryHandle, ObservatoryObserver, attach_observatory
from .reporter import emit_processor_state

__all__ = [
    "ObservatoryHandle",
    "ObservatoryObserver",
    "attach_observatory",
    "emit_processor_state",
]
