"""HTTP 请求、数据库任务和队列消息共用的链路标识。"""

from contextvars import ContextVar
from uuid import uuid4

from starlette.datastructures import Headers, MutableHeaders, State
from starlette.types import ASGIApp, Message, Receive, Scope, Send


_trace_id: ContextVar[str] = ContextVar("trace_id", default="")


def get_trace_id() -> str:
    """后台直接创建任务时也生成链路号；请求内总是复用中间件绑定的值。"""

    return _trace_id.get() or uuid4().hex


class TraceIdMiddleware:
    """在请求上下文中绑定链路号，并在响应开始时回写，包括流式响应。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        incoming = Headers(scope=scope).get("x-trace-id", "").strip()
        # 表字段最多 64 字符，控制字符不可进入日志或原样写回响应头。
        valid = 0 < len(incoming) <= 64 and incoming.isascii() and incoming.isprintable()
        trace_id = incoming if valid else uuid4().hex
        # 未处理异常由最外层 ServerErrorMiddleware 生成响应，此时 ContextVar 已恢复。
        State(scope.setdefault("state", {})).trace_id = trace_id
        token = _trace_id.set(trace_id)

        async def send_with_trace(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["X-Trace-Id"] = trace_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_trace)
        finally:
            _trace_id.reset(token)
