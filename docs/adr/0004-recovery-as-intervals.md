# ADR 0004: Report recovery as intervals, not points

Status: accepted

## Context

The observer samples on a fixed cadence. The true moment of recovery lies between the last failed sample and
the first sample of a sustained success, so any single number is either optimistic or invented.

## Decision

Recovery is reported as `(lower, upper]` seconds after fault activation, using the observer's own timestamps.
A run with no failed sample is `no_observed_outage`, a run that ends before sustained success is `censored`,
and a run with missing samples around the change is `inconclusive`. Missing replication markers count as gaps.

## Consequences

- Reported numbers can always be recomputed from the journal (`regionpulse report` does this).
- Summaries use the upper bound, which is the honest worst case for a recovery objective.
- Golden tests (`test_t14a_golden_recovery_interval` and others) pin the edge cases.
