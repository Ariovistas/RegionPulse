# ADR 0003: HMAC signatures show integrity, not provenance

Status: accepted

## Context

The plan asks for signed evidence bundles. A real provenance signature needs a key that only the producer
holds and a way for readers to trust its public half, which is out of scope for a local lab.

## Decision

Bundles carry a SHA-256 listing of every file. When a key file is given, the listing is signed with
HMAC-SHA256 into `bundle.sig`. `bundle verify` reports the signature as `valid`, `INVALID`, `absent`, or present but not checked
when no key is given. The key must be at least 16 bytes and is never written into the bundle.

## Consequences

- Anyone with the key can produce a valid signature, so the signature proves the bundle was not edited since
  signing, not who produced it. The report and README say this plainly.
- Moving to asymmetric signatures later only changes `sign_listing` and `verify_bundle`.
