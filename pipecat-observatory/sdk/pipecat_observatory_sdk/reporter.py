"""Processor widget reports. Failures are swallowed so a bot never sees them."""

from __future__ import annotations

from typing import Any

_active_handle: Any = None


def set_active_handle(handle: Any) -> None:
    global _active_handle
    _active_handle = handle


def active_handle() -> Any:
    return _active_handle


def emit_processor_state(processor: Any, status: str, widgets: list | None) -> None:
    """Report a processor's declarative widgets through the active observatory.

    ``processor`` may be a Pipecat processor or a ``proc_*`` id string.
    When nothing is attached, the call is a no-op.
    """
    handle = _active_handle
    if handle is None:
        return
    try:
        handle.emit_processor_state(processor, status, widgets)
    except Exception:
        return
