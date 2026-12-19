#!/usr/bin/env bash
# End-to-end demo: simulated two-region failover, a signed evidence bundle, verification,
# seeded trials and the offline AWS checks. Needs only Python 3.11+ (no cloud account).
set -euo pipefail
cd "$(dirname "$0")/.."

OUT="${OUT:-demo-output}"
rm -rf "$OUT"
mkdir -p "$OUT"

# Test-only signing key. It is generated here and never committed; do not reuse it.
KEY="$OUT/demo-signing.key"
python3 -c "import secrets; print(secrets.token_hex(32))" > "$KEY"

echo "== 1. Simulated two-region scenario (three bounded experiments) =="
regionpulse demo --out "$OUT" --sign-key-file "$KEY"

echo
echo "== 2. Verify the evidence bundle and its signature =="
regionpulse bundle verify --bundle "$OUT/bundle" --key-file "$KEY"

echo
echo "== 3. 50 seeded failover trials =="
regionpulse trials --count 50 --seed 7 --out "$OUT/trials" | tail -8

echo
echo "== 4. Offline infrastructure checks (nothing is applied, no AWS calls) =="
regionpulse iac check --dir infra
regionpulse aws preflight || true
regionpulse aws estimate | tail -6

echo
echo "Open $OUT/bundle/report.html in a browser for the evidence report."
echo "Run 'regionpulse local up --seed-days 7' for the live status page and operator console."
