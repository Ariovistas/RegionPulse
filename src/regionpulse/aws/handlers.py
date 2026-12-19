"""Lambda entry points for the AWS phase (packaging and deploy are not done in this repository).

* ``public_api_handler``: API Gateway HTTP API (payload v2) -> ``RegionApp`` on ``DynamoStore``.
* ``scheduled_writer_handler``: EventBridge Scheduler -> one ``RegionalWriter`` slot.

Both build their dependencies through injectable factories so tests run them on the fake client.
Environment: REGIONPULSE_REGION, REGIONPULSE_MANIFEST (JSON), REGIONPULSE_EVENTS_TABLE.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import Any

from ..api import RegionApp
from ..clock import SystemClock
from ..config import validate_manifest
from ..lambda_adapter import event_to_request, response_to_result
from ..probe import RegionalWriter
from .dynamo import DynamoStore


def _env(env: dict[str, str]):
    region = env["REGIONPULSE_REGION"]
    manifest = validate_manifest(json.loads(env["REGIONPULSE_MANIFEST"]))
    if region not in manifest.regions:
        raise ValueError("REGIONPULSE_REGION is not one of the manifest's regions")
    return region, manifest, env.get("REGIONPULSE_EVENTS_TABLE", "regionpulse-events")


def build_public_api(client_factory: Callable[[str], Any], env: dict[str, str] | None = None, clock=None):
    region, manifest, table = _env(env if env is not None else dict(os.environ))
    clock = clock or SystemClock()
    store = DynamoStore(client_factory(region), region, clock, table)
    app = RegionApp(region, manifest, store, clock)

    def handler(event: dict, context: Any) -> dict:
        return response_to_result(app.handle(event_to_request(event)))

    return handler


def build_scheduled_writer(client_factory: Callable[[str], Any], synthetic_endpoint, env: dict[str, str] | None = None,
                           clock=None):
    region, manifest, table = _env(env if env is not None else dict(os.environ))
    clock = clock or SystemClock()
    store = DynamoStore(client_factory(region), region, clock, table)
    writer = RegionalWriter(region, manifest, store, synthetic_endpoint, clock)

    def handler(event: dict, context: Any) -> dict:
        # EventBridge Scheduler passes the scheduled time; duplicates of a slot are replays, not new probes.
        scheduled = event.get("scheduled_at")
        from ..canonical import parse_utc

        acks = writer.run_slot(parse_utc(scheduled) if isinstance(scheduled, str) else None)
        return {"region": region, "acks": [{k: a[k] for k in ("sk", "status")} for a in acks]}

    return handler
