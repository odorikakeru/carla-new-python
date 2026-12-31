"""Experimental scaffold for a redesigned CARLA Python client."""

from .dispatching import (
    FrameDispatcher,
    FrameDispatcherClosed,
    FrameDispatchError,
    FrameDispatchFailure,
    ScopeDispatchDiagnostics,
)
from .scheduling import (
    CallbackGraphError,
    CallbackPhase,
    CallbackPlan,
    CallbackScope,
    FrameData,
    RegisteredCallback,
)

__all__ = [
    'CallbackGraphError',
    'CallbackPhase',
    'CallbackPlan',
    'CallbackScope',
    'FrameDispatchError',
    'FrameDispatchFailure',
    'FrameDispatcher',
    'FrameDispatcherClosed',
    'FrameData',
    'RegisteredCallback',
    'ScopeDispatchDiagnostics',
]
