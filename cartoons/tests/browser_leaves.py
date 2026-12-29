from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from playwright.sync_api import sync_playwright

from .browser_smoke import launch


@override_settings(
    STATIC_URL="/static/", ALLOWED_HOSTS=["localhost", "testserver"],
    INTERNAL_IPS=[], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False,
)
class LeafBrowser(StaticLiveServerTestCase):
    def test_issue(self):
        admin = User.objects.create_superuser("treasurer")
        self.client.force_login(admin)
        with sync_playwright() as pw:
            browser = launch(pw)
            page = browser.new_page()
            name = settings.SESSION_COOKIE_NAME
            page.context.add_cookies([{
                "name": name, "value": self.client.cookies[name].value,
                "url": self.live_server_url,
            }])
            page.goto(self.live_server_url + "/leaves/")
            self.assertTrue(page.locator(
                'img[alt="Листики"]').evaluate("img => img.naturalWidth > 0"))
            wallet = page.locator('.navbar a[href="/leaves/"]')
            account = page.locator("#userDropdown")
            self.assertLess(
                wallet.bounding_box()["x"], account.bounding_box()["x"],
            )
            page.get_by_role("link", name="Казна").click()
            page.locator('[name="amount"]').fill("7500")
            page.locator('[name="reason"]').fill("Начальный выпуск")
            page.get_by_role("button", name="Изменить объём выпуска").click()
            page.get_by_text("Начальный выпуск").wait_for()
            self.assertIn("7500", page.locator("h1").inner_text())
            icon = page.locator('strong + img[alt="листиков"]')
            self.assertTrue(icon.evaluate("""img => img.naturalWidth > 0 &&
                img.src === document.querySelector('img[alt="Листики"]').src &&
                img.getBoundingClientRect().left >=
                img.previousElementSibling.getBoundingClientRect().right"""))
            page.set_viewport_size({"width": 375, "height": 780})
            self.assertTrue(page.evaluate(
                "document.documentElement.scrollWidth <= innerWidth"))
            browser.close()
