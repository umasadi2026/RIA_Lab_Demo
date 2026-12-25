"""Only the standalone A02 runtime sets this context. No global tool replacement."""
from contextvars import ContextVar
from functools import wraps

_a02_parent = ContextVar("a02_parent", default=None)


def _observed(tool):
    @wraps(tool)
    def call(*args, **kwargs):
        parent = _a02_parent.get()
        if parent is None:
            return tool(*args, **kwargs)
        from backend.traceability.tools import _observe_a02
        with _observe_a02(parent, tool.__name__) as record:
            result = tool(*args, **kwargs)
            record(result)
            return result
    return call
