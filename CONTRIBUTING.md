# Contributing

Thanks for taking a look. RegionPulse is small on purpose: the core is Python standard library only, and every
behaviour the plan cares about has a test.

## Set up

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

Node 18 or newer is optional; it runs the browser model tests.

## Before you open a pull request

```bash
ruff check .
pytest -q
node --test tests/web/*.test.js
regionpulse demo --out /tmp/rp-demo        # every gate up to G09 should pass
regionpulse iac check --dir infra          # if you touched infra/
```

## Ground rules

- **No new runtime dependencies** in the core package. Optional extras (`aws`, `screenshots`) are fine.
- **Nothing calls a cloud API** from tests, the demo or CI. Use the fake DynamoDB client.
- **Honest numbers.** Missing evidence is UNKNOWN or a gap, never zero or "operational". Recovery is an interval.
- **Faults always expire on their own.** A new experiment needs a scenario in `experiment.py`, a cap, and a test
  that it ends without the controller.
- **Plan traceability.** If a test covers a plan test (T01A-T18C), start its name with the id, for example
  `test_t07a_...`, and update [docs/traceability.md](docs/traceability.md). `tests/test_traceability.py` checks it.
- **No secrets, even fake-looking real ones.** Test keys must read as test keys (`test-only-...`).
- **Alert rules** need a runbook section in [docs/operations.md](docs/operations.md) with a matching anchor.
