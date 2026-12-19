# ADR 0002: Simulated regions as the default way to run

Status: accepted

## Context

The plan targets two AWS regions. Running that costs money, needs an account, and makes every run depend on
the network. A portfolio project also has to work for someone who clones it and has nothing set up.

## Decision

The default way to run RegionPulse is two simulated regions: either in one process on a simulated clock
(`regionpulse demo`, `trials`) or as separate loopback servers (`regionpulse local up`, Docker). The AWS design
is kept as Terraform and as code behind interfaces (`DynamoStore`, Lambda handlers) that the same tests run
against a fake client.

## Consequences

- Every run is reproducible and the demo finishes in seconds.
- Results describe the lab, not AWS. Gates G11 and G12 say "not run", and the report says so in its header.
- Behaviours that only AWS has (DNS resolver caching, global table conflict resolution, real FIS actions) are
  modelled, not observed. [traceability.md](../traceability.md) marks those tests as needing AWS.
