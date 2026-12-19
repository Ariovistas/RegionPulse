"""Capture the README screenshots from a running local stack.

Needs Playwright with Chromium. Without installing anything locally, the official image works:

    docker compose up -d --build            # or: regionpulse local up --manifest examples/local-live.json --seed-days 7
    docker run --rm --network host -v "$PWD:/w" -w /w mcr.microsoft.com/playwright/python:v1.55.0-noble \
        python scripts/screenshots.py http://127.0.0.1:8740 http://127.0.0.1:8749 "$(cat TOKEN_FILE)" docs/screenshots \
        [path/to/report.html]

It prints any browser console errors and exits non-zero if there were any.
"""

import asyncio
import sys
from pathlib import Path

from playwright.async_api import async_playwright

STATUS, ADMIN, TOKEN, OUT = sys.argv[1:5]
REPORT = sys.argv[5] if len(sys.argv) > 5 else None
SIZE = {"width": 1440, "height": 960}


async def main() -> int:
    errors: list[str] = []
    Path(OUT).mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        ctx = await browser.new_context(viewport=SIZE, device_scale_factor=1, color_scheme="light")
        page = await ctx.new_page()
        page.on("console", lambda m: m.type == "error" and errors.append(f"{page.url}: {m.text}"))
        page.on("pageerror", lambda e: errors.append(f"{page.url}: {e}"))

        await page.goto(f"{STATUS}/")
        await page.wait_for_selector("#services li")
        await page.wait_for_timeout(1500)
        await page.screenshot(path=f"{OUT}/status-page.png", full_page=True)

        await page.goto(f"{STATUS}/#/service/checkout-api")
        await page.wait_for_selector("#detail:not([hidden]) #detail-body *")
        await page.wait_for_timeout(1500)
        await page.screenshot(path=f"{OUT}/service-detail.png", full_page=True)

        await page.goto(f"{ADMIN}/console")
        await page.fill("#token", TOKEN)
        await page.press("#token", "Enter")
        await page.wait_for_selector("#app:not([hidden])")
        await page.wait_for_timeout(2500)
        await page.screenshot(path=f"{OUT}/operator-console.png", full_page=True)

        if REPORT:
            await page.goto(Path(REPORT).resolve().as_uri())
            await page.wait_for_timeout(500)
            await page.screenshot(path=f"{OUT}/evidence-report.png", full_page=True)
        await browser.close()
    for e in errors:
        print("console error:", e)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
