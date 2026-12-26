"""Invocation-local instrumentation for the standalone runtime adapters."""
from contextvars import ContextVar
from functools import wraps

_parent = ContextVar("tool_parent", default=None)
_a02_parent = _parent  # Existing A02 adapter binding.


def _observed(tool):
    @wraps(tool)
    def call(*args, **kwargs):
        parent = _parent.get()
        if parent is None:
            return tool(*args, **kwargs)
        from backend.traceability.tools import _observe
        with _observe(parent, tool.__name__) as record:
            result = tool(*args, **kwargs)
            record(result)
            return result
    return call
