"""Typed secrets (passwords, card numbers, OTPs) must never reach memory or snapshots."""

from __future__ import annotations

import pytest

from agent_browser import Browser

HTML = """
<!DOCTYPE html>
<html><head><title>Login</title></head>
<body>
  <form>
    <label for="user">User</label><input id="user" name="user" type="text" />
    <label for="pw">Pass</label><input id="pw" name="pw" type="password" />
    <label for="code">Code</label><input id="code" name="code" autocomplete="one-time-code" />
    <label for="card">Card</label><input id="card" name="card" autocomplete="billing cc-number" />
    <input id="prefilled" type="password" value="hunter2-attr" />
  </form>
</body></html>
"""


@pytest.fixture
async def page():
    async with Browser(headless=True) as browser:
        yield await browser.set_content(HTML)


def _fill_values(page):
    return {a["target"]["selector"]: a["value"] for a in page.memory.actions() if a.get("type") == "fill"}


@pytest.mark.asyncio
async def test_fill_masks_password_otp_and_card_values(page):
    await page.fill("#user", "alice")
    await page.fill("#pw", "s3cret-pass")
    await page.fill("#code", "123456")
    await page.fill("#card", "4111111111111111")
    values = _fill_values(page)
    assert values == {"#user": "alice", "#pw": "***", "#code": "***", "#card": "***"}


@pytest.mark.asyncio
async def test_snapshot_never_exposes_password_values(page):
    await page.fill("#pw", "s3cret-pass")
    snap = await page.snapshot()
    dumped = snap.model_dump_json()
    assert "s3cret-pass" not in dumped
    assert "hunter2-attr" not in dumped
    pw = next(e for e in snap.elements if e.attributes.get("id") == "pw")
    assert pw.value == "***"
    await page.fill("#card", "4111111111111111")
    assert "4111111111111111" not in (await page.snapshot()).model_dump_json()
    empty = await page.snapshot()
    assert any(e.attributes.get("id") == "user" and e.value == "" for e in empty.elements)
