from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from playwright.sync_api import sync_playwright

from cartoons.models import Cartoon, Medal

from .browser_smoke import launch


@override_settings(
    STATIC_URL="/static/", ALLOWED_HOSTS=["localhost", "testserver"],
    INTERNAL_IPS=[], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False,
)
class MedalBrowser(StaticLiveServerTestCase):
    def test_mobile(self):
        author = User.objects.create_user("artist")
        item = Cartoon.objects.create(author=author, title="Мульт")
        for i in range(16):
            Medal.objects.create(
                cartoon=item, giver=User.objects.create_user(f"user{i}"),
            )
        self.client.force_login(author)
        with sync_playwright() as pw:
            browser = launch(pw)
            page = browser.new_page(viewport={"width": 375, "height": 780})
            page.set_default_timeout(6000)
            name = settings.SESSION_COOKIE_NAME
            page.context.add_cookies([{
                "name": name, "value": self.client.cookies[name].value,
                "url": self.live_server_url,
            }])
            page.goto(self.live_server_url + reverse("detail", args=[item.pk]))
            icons = page.locator(".medal-icon:visible")
            self.assertLess(icons.count(), 16)
            icons.first.hover()
            page.locator(".popover-body img").wait_for()
            self.assertIn("user15", page.locator(".popover-body").inner_text())
            page.locator(".medal-toggle").click()
            self.assertEqual(icons.count(), 16)
            page.once("dialog", lambda dialog: dialog.accept())
            icons.first.click()
            page.get_by_text("За медаль начислено 1000 листиков.").wait_for()
            browser.close()
