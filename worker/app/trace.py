"""为一次队列消费绑定链路号，退出时恢复上下文，避免后续任务串号。"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4


_trace_id: ContextVar[str] = ContextVar("trace_id", default="")


def get_trace_id() -> str:
    """读取本次消费的链路号，兼容旧消息和脱离队列的任务。"""

    return _trace_id.get() or uuid4().hex


@contextmanager
def bind_trace_id(trace_id: str | None) -> Iterator[str]:
    value = trace_id or uuid4().hex
    token = _trace_id.set(value)
    try:
        yield value
    finally:
        _trace_id.reset(token)
