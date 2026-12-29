from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from playwright.sync_api import sync_playwright

from cartoons.models import Cartoon, Comment
from .browser_smoke import launch


@override_settings(
    STATIC_URL="/static/", ALLOWED_HOSTS=["localhost", "testserver"],
    INTERNAL_IPS=[], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False,
)
class LatestBrowser(StaticLiveServerTestCase):
    def test_layout(self):
        item = Cartoon.objects.create(title="Мульт", preview="test.gif")
        user = User.objects.create(username="reader")
        self.client.force_login(user)
        Comment.objects.create(
            cartoon=item, author=user, text="длинный" * 200,
        )
        with sync_playwright() as pw:
            browser = launch(pw)
            page = browser.new_page()
            page.set_default_timeout(5000)
            key = settings.SESSION_COOKIE_NAME
            page.context.add_cookies([{
                "name": key, "value": self.client.cookies[key].value,
                "url": self.live_server_url,
            }])
            for width in (1280, 768, 375):
                page.set_viewport_size({"width": width, "height": 800})
                page.goto(self.live_server_url)
                block = page.locator("#latest-comments")
                block.wait_for()
                self.assertTrue(block.evaluate(
                    "e => e.scrollWidth <= e.clientWidth && "
                    "e.offsetTop > e.previousElementSibling.offsetTop"
                ))
                self.assertTrue(block.locator(".desc-clamp").evaluate(
                    "e => e.scrollHeight > e.clientHeight && "
                    "e.clientHeight <= 3 * parseFloat("
                    "getComputedStyle(e).lineHeight) + 1"
                ))
                if width == 768:
                    block.locator("[data-like]").click()
                    block.locator('[aria-pressed="true"]').wait_for()
                if width < 768:
                    grid = page.locator(".col-md-9").first.bounding_box()
                    self.assertGreater(
                        block.bounding_box()["y"], grid["y"] + grid["height"],
                    )
            browser.close()
