# ADR 0001: Sparse secondary index in the DynamoDB adapter

Status: accepted

## Context

The DynamoDB store needs one query the base table cannot answer cheaply: list the incidents in a region,
newest first. Observations and heartbeats are written every slot for every service and region, so they make
up almost all writes.

## Decision

Only incident rows (`kind = "inc"`) get the `gsi1pk` and `gsi1sk` attributes. Every other row leaves them
out, so DynamoDB does not write those rows to the index. `query_prefix` refuses any other kind with a clear
error instead of returning an empty list.

## Consequences

- Observation and heartbeat writes cost one write instead of two.
- A new query over observations needs its own access pattern (the base table already serves the history API).
- The store contract test `test_dynamo_prefix_index_is_sparse` pins this behaviour.
