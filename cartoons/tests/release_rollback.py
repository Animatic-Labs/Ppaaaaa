"""Offline AFX rollback drill. Use a fresh Chromium profile, no real drafts."""
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from cartoons.tests.browser_smoke import draw_stroke


ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT.parent / "AnimateFX" / "web" / "index.html"
PIN = ROOT / "components" / "AnimateFX" / "web" / "index.html"


def run(browser):
    context = browser.new_context(offline=True)
    page = context.new_page()
    page.on("dialog", lambda dialog: dialog.accept())
    component = page.locator("animate-fx")
    canvas = page.locator("#draw-canvas")
    title = page.locator("#modal-title")
    pixels = None
    for path, api, name, change in [
        (WORK, "1.4", None, "working"),
        (PIN, "1.2", "working", "rollback"),
        (WORK, "1.4", "rollback", None),
    ]:
        page.goto(path.as_uri())
        expect(component).to_have_js_property("apiVersion", api)
        if name:
            page.locator("#draft-list .btn-primary").first.click()
            expect(title).to_have_value(name)
            expect(component).to_have_js_property("editable", True)
            assert canvas.evaluate("c => c.toDataURL()") == pixels
        else:
            draw_stroke(page)
            pixels = canvas.evaluate("c => c.toDataURL()")
        if change:
            title.evaluate("""(input, name) => {
                input.value = name;
                input.dispatchEvent(new Event("input"));
                window.dispatchEvent(new Event("blur"));
            }""", change)
            expect(page.locator("#draft-status")).to_have_text(
                "Сохранено в браузере", timeout=15000
            )
        print("OK", api, name, change, flush=True)
    context.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome")
        try:
            run(browser)
        finally:
            browser.close()
