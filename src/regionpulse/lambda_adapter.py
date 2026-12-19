"""Run ``RegionApp.handle`` behind API Gateway (HTTP API, payload v2).

Only the event translation lives here. ``regionpulse.aws.handlers`` builds the Lambda entry points
on top of it with the DynamoDB-backed store (``regionpulse.aws.dynamo``), and the tests run those
handlers on a fake DynamoDB client. Nothing in this module imports boto3 or talks to AWS.
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from typing import Any

from .transport import Request, Response

MAX_EVENT_BODY = 16 * 1024


def event_to_request(event: dict[str, Any]) -> Request:
    http = (event.get("requestContext") or {}).get("http") or {}
    body = event.get("body") or ""
    raw = base64.b64decode(body) if event.get("isBase64Encoded") else body.encode("utf-8")
    if len(raw) > MAX_EVENT_BODY:
        raw = b""
    return Request(
        method=str(http.get("method", "GET")).upper(),
        path=str(event.get("rawPath") or "/"),
        query={str(k): str(v) for k, v in (event.get("queryStringParameters") or {}).items()},
        headers={str(k).lower(): str(v) for k, v in (event.get("headers") or {}).items()},
        body=raw,
    )


def response_to_result(resp: Response) -> dict[str, Any]:
    return {"statusCode": resp.status, "headers": dict(resp.headers), "body": resp.body.decode("utf-8"),
            "isBase64Encoded": False}


def make_handler(app_factory: Callable[[], Any]) -> Callable[[dict, Any], dict]:
    """Build a Lambda entry point. ``app_factory`` is called once per cold start."""
    app = None

    def handler(event: dict, context: Any) -> dict:
        nonlocal app
        if app is None:
            app = app_factory()
        return response_to_result(app.handle(event_to_request(event)))

    return handler
