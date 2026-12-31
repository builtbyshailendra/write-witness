"""Check saved evidence at multiple screen sizes. Uses optional Playwright and Chromium."""
import sys
import os
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

root = Path(__file__).resolve().parent
base = sys.argv[1] if len(sys.argv) == 2 else "http://demo.test/"
captures = {"lab.html", "lab.js", "index.html", "examples/recovery.json",
            "examples/compatibility.json", "examples/live_pair.json"}


def serve(route):
    name = route.request.url.removeprefix(base)
    if name in captures:
        route.fulfill(path=root / name)
    else:
        route.abort()


with sync_playwright() as driver:
    browser = driver.chromium.launch(channel=os.getenv("BROWSER_CHANNEL"))
    page = browser.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    if base == "http://demo.test/":
        page.route("**/*", serve)
    page.goto(base + "index.html")
    page.locator(".explore a").first.click()
    for width in (1440, 768, 390, 320):
        page.set_viewport_size({"width": width, "height": 820})
        for mode, rows in [
            ("restore", [(1,0,[1,1,1]),(2,1,[1,2,2])]),
            ("rollout", [(1,0,[200,1,1]),(2,1,[201,2,2]),(2,1,[201,2,2]),(2,1,[201,2,2])]),
            ("race", [(5,0,[10,5,5]),(10,5,[10,10,10])])
        ]:
            page.locator(f'[data-mode="{mode}"]').click()
            buttons = page.locator("#choices button")
            expect(buttons).to_have_count(len(rows))
            for index, (tickets, extra, metrics) in enumerate(rows):
                buttons.nth(index).click()
                expect(page.locator("#result")).to_be_visible()
                assert page.locator(".stripe i").count() == tickets
                assert page.locator(".stripe .more").count() == extra
                assert [int(n) for n in page.locator("#metrics strong").all_text_contents()] == metrics
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (mode, width)
                if os.getenv("LAB_PREVIEW") and index == 1 and mode == "race" and width in (390,1440):
                    page.screenshot(path=Path(os.environ["LAB_PREVIEW"]) / f"witness-{width}.png", full_page=True)
    page.route("**/recovery.json", lambda route: route.fulfill(status=503, body="Offline"))
    page.locator('[data-mode="restore"]').click()
    expect(page.locator("#intro")).to_contain_text("could not be loaded")
    expect(page.locator("#result")).to_be_hidden()
    page.locator('[data-mode="race"]').click()
    expect(page.locator("#result")).to_be_visible()
    # A slow response for a previous view must never replace the current result.
    held = []
    page.route("**/compatibility.json", lambda route: held.append(route))
    with page.expect_request("**/compatibility.json"):
        page.locator('[data-mode="rollout"]').click()
    page.locator('[data-mode="race"]').click()
    expect(page.locator("#result")).to_be_visible()
    assert len(held) == 1
    with page.expect_response("**/compatibility.json"):
        held[0].fulfill(path=root / "examples/compatibility.json")
    page.evaluate("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve())))")
    expect(page.locator("#label")).to_have_text("Two clients per key")
    expect(page.locator("#choices button")).to_have_count(2)
    assert not errors, errors
    browser.close()
    print("Eight captured scenarios at four widths, failed fetch and recovery passed.")
