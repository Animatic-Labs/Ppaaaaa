from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from playwright.sync_api import sync_playwright

from cartoons.leaves import transfer
from .browser_smoke import launch


@override_settings(
    STATIC_URL="/static/", ALLOWED_HOSTS=["localhost", "testserver"],
    INTERNAL_IPS=[], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False,
)
class StudioBrowser(StaticLiveServerTestCase):
    def test_mobile(self):
        u = User.objects.create_user("artist")
        transfer(u, 10000, "award", "Приз")
        self.client.force_login(u)
        with sync_playwright() as pw:
            browser = launch(pw)
            page = browser.new_page(viewport={"width": 375, "height": 780})
            page.set_default_timeout(10000)
            name = settings.SESSION_COOKIE_NAME
            page.context.add_cookies([{
                "name": name, "value": self.client.cookies[name].value,
                "url": self.live_server_url,
            }])
            page.goto(self.live_server_url + reverse("studios"))
            page.get_by_text("Создать студию", exact=True).click()
            page.locator("main input[name=name]").fill("Коты")
            page.locator("button[value=create]").click()
            page.get_by_role("heading", name="Коты").wait_for()
            page.get_by_text("Чат, объявления и доска идей").click()
            page.locator("textarea[name=text]").first.fill("Привет!")
            page.locator("button[value=chat]").click()
            page.get_by_text("Чат, объявления и доска идей").click()
            page.get_by_text("Привет!", exact=True).wait_for()
            page.get_by_text("Правила и журнал", exact=True).click()
            self.assertTrue(page.evaluate(
                "document.documentElement.scrollWidth <= innerWidth"
            ))
            browser.close()
