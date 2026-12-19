"""Minimal request/response types and two endpoint kinds.

``InProcessEndpoint`` calls a handler directly (simulated demo and tests, no sockets).
``HttpEndpoint`` talks to a loopback server with a hard timeout, no redirects and a response cap.
Both expose the same ``request`` method so routers, probes and the observer do not care which.
"""

from __future__ import annotations

import http.client
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

MAX_RESPONSE_BYTES = 256 * 1024


class EndpointTimeout(Exception):
    pass


class EndpointError(Exception):
    """Connection refused, reset or otherwise unreachable."""


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, str] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""

    @classmethod
    def from_target(cls, method: str, target: str, headers: dict | None = None, body: bytes = b"") -> Request:
        parts = urlsplit(target)
        return cls(method.upper(), parts.path or "/", dict(parse_qsl(parts.query, keep_blank_values=True)),
                   {k.lower(): v for k, v in (headers or {}).items()}, body)

    @property
    def target(self) -> str:
        return self.path + (("?" + urlencode(self.query)) if self.query else "")


@dataclass
class Response:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


def json_response(status: int, obj: Any, headers: dict | None = None, content_type: str = "application/json") -> Response:
    h = {"content-type": content_type, "cache-control": "no-store"}
    h.update(headers or {})
    return Response(status, h, json.dumps(obj, ensure_ascii=False, indent=None).encode("utf-8"))


Handler = Callable[[Request], Response]


class InProcessEndpoint:
    def __init__(self, name: str, handler: Handler) -> None:
        self.name = name
        self.handler = handler
        self.down = False  # simulates a stopped process: connection refused

    def request(self, req: Request, timeout: float) -> Response:
        if self.down:
            raise EndpointError(f"{self.name} is not accepting connections")
        return self.handler(req)


class HttpEndpoint:
    def __init__(self, name: str, host: str, port: int) -> None:
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("the local profile only talks to loopback addresses")
        self.name = name
        self.host = host
        self.port = port

    def request(self, req: Request, timeout: float) -> Response:
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            conn.request(req.method, req.target, body=req.body or None, headers=req.headers)
            resp = conn.getresponse()  # http.client never follows redirects
            body = resp.read(MAX_RESPONSE_BYTES + 1)
            if len(body) > MAX_RESPONSE_BYTES:
                raise EndpointError("response exceeded size cap")
            return Response(resp.status, {k.lower(): v for k, v in resp.getheaders()}, body)
        except TimeoutError:
            raise EndpointTimeout(f"{self.name} timed out after {timeout}s") from None
        except (ConnectionError, OSError, http.client.HTTPException) as exc:
            raise EndpointError(f"{self.name}: {exc.__class__.__name__}") from None
        finally:
            conn.close()
