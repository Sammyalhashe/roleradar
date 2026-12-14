"""A real HTTP mock of the LLM vendor APIs: scripted responses per (method, path), every request recorded."""

import asyncio
import json
import socket
import threading
import time
from collections import defaultdict, deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route


@dataclass
class RecordedRequest:
    method: str
    path: str
    headers: dict[str, str]
    query: dict[str, str]
    json: Any


@dataclass
class _Scripted:
    body: Any
    status: int = 200
    delay_s: float = 0.0
    content_type: str | None = None
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class MockLLM:
    requests: list[RecordedRequest] = field(default_factory=list)
    url: str = ""
    max_in_flight: int = 0
    _routes: dict[tuple[str, str], deque[_Scripted]] = field(default_factory=lambda: defaultdict(deque))
    _in_flight: int = 0

    def reset(self) -> None:
        self.requests.clear()
        self._routes.clear()
        self.max_in_flight = 0

    def queue(
        self,
        method: str,
        path: str,
        body: Any,
        status: int = 200,
        delay_s: float = 0.0,
        content_type: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        """Queue one response; `body` may be a callable taking the RecordedRequest."""
        self._routes[(method.upper(), path)].append(
            _Scripted(body, status, delay_s, content_type, headers or {})
        )

    def last(self, path: str | None = None) -> RecordedRequest:
        matching = [r for r in self.requests if path is None or r.path == path]
        return matching[-1]

    async def _handle(self, request: Request) -> Response:
        raw = await request.body()
        try:
            payload = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            payload = raw.decode(errors="replace")
        record = RecordedRequest(
            request.method,
            request.url.path,
            {k.lower(): v for k, v in request.headers.items()},
            dict(request.query_params),
            payload,
        )
        self.requests.append(record)
        queue = self._routes.get((request.method, request.url.path))
        if not queue:
            return JSONResponse({"error": f"no mock response for {request.method} {request.url.path}"}, 599)
        scripted = queue.popleft()
        self._in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self._in_flight)
        try:
            if scripted.delay_s:
                await asyncio.sleep(scripted.delay_s)
        finally:
            self._in_flight -= 1
        body = scripted.body(record) if callable(scripted.body) else scripted.body
        if isinstance(body, str):
            return Response(
                body,
                scripted.status,
                media_type=scripted.content_type or "text/plain",
                headers=scripted.headers,
            )
        return JSONResponse(body, scripted.status, headers=scripted.headers)

    def app(self) -> Starlette:
        methods = ["GET", "POST", "PUT", "PATCH", "DELETE"]
        return Starlette(routes=[Route("/{path:path}", self._handle, methods=methods)])

    @classmethod
    @contextmanager
    def running(cls) -> Iterator["MockLLM"]:
        mock = cls()
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(mock.app(), log_level="warning", lifespan="off"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("mock LLM server failed to start")
            time.sleep(0.01)
        mock.url = f"http://127.0.0.1:{port}"
        try:
            yield mock
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            sock.close()


def chat_response(content: str | None = None, tool_calls: list[dict] | None = None, **message: Any) -> dict:
    msg: dict[str, Any] = {"role": "assistant", "content": content, **message}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return {"id": "chatcmpl-1", "object": "chat.completion", "choices": [{"index": 0, "message": msg}]}


def chat_tool_call(call_id: str, name: str, arguments: dict) -> dict:
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


def anthropic_response(content: list[dict], stop_reason: str = "end_turn") -> dict:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "content": content,
        "stop_reason": stop_reason,
    }


def responses_message(text: str, annotations: list[dict] | None = None) -> dict:
    return {
        "type": "message",
        "role": "assistant",
        "content": [{"type": "output_text", "text": text, "annotations": annotations or []}],
    }


def responses_response(output: list[dict]) -> dict:
    return {"id": "resp_1", "object": "response", "output": output}
