from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from playwright.sync_api import sync_playwright

from .browser_smoke import launch


class LegalPages(StaticLiveServerTestCase):
    def test_text_links_are_underlined_without_hover(self):
        with sync_playwright() as pw:
            browser = launch(pw)
            page = browser.new_page()
            page.goto(self.live_server_url + "/leaves/refunds/")
            decoration = "el => getComputedStyle(el).textDecorationLine"
            for winter in (True, False):
                page.locator("#winter-style").evaluate(
                    "(link, enabled) => link.disabled = !enabled", winter)
                for selector in (
                    'main a[href="https://help.boosty.to/"]',
                    'footer a[href="/terms/"]',
                ):
                    self.assertIn("underline", page.locator(
                        selector).evaluate(decoration))
                for selector in (".navbar .btn", ".navbar .nav-link"):
                    self.assertEqual("none", page.locator(
                        selector).first.evaluate(decoration))
            browser.close()

    def test_notice_does_not_cover_footer(self):
        with sync_playwright() as pw:
            browser = launch(pw)
            page = browser.new_page()
            for path in (
                "/terms/", "/privacy-policy/", "/leaves/services/",
                "/leaves/offer/", "/leaves/refunds/", "/leaves/contacts/",
            ):
                page.goto(self.live_server_url + path)
                banner = page.locator("#cookieBanner")
                for width, height in ((1280, 720), (320, 568)):
                    page.set_viewport_size({"width": width, "height": height})
                    page.evaluate("scrollTo(0, document.body.scrollHeight)")
                    self.assertTrue(page.evaluate(
                        "document.documentElement.scrollWidth <= innerWidth"
                    ), path)
                    footer = page.locator("footer").bounding_box()
                    box = banner.bounding_box()
                    self.assertLessEqual(footer["y"] + footer["height"],
                                         box["y"] + 1)
                    self.assertAlmostEqual(box["y"] + box["height"],
                                           height, delta=1)
                page.locator("#cookieBannerOk").click()
                self.assertTrue(banner.is_hidden())
                page.evaluate("localStorage.removeItem('cookieBannerSeen')")
            browser.close()
