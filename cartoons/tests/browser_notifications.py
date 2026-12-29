from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.db import transaction
from django.test import override_settings
from django.urls import reverse
from playwright.sync_api import sync_playwright

from cartoons.models import Notification
from cartoons.notifications import notify
from .browser_smoke import launch


@override_settings(
    STATIC_URL="/static/", ALLOWED_HOSTS=["localhost", "testserver"],
    INTERNAL_IPS=[], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False,
)
class BellBrowser(StaticLiveServerTestCase):
    def test_bell(self):
        owner = User.objects.create_user("artist")
        actor = User.objects.create_user("reader")
        self.client.force_login(owner)
        for width in [1280, 375]:
            with transaction.atomic():
                notify(owner.pk, "gift", actor, message="<script>")
                notify(owner.pk, "mute", message="Спам")
            with sync_playwright() as pw:
                browser = launch(pw)
                page = browser.new_page(
                    viewport={"width": width, "height": 780}, has_touch=True,
                )
                page.set_default_timeout(5000)
                key = settings.SESSION_COOKIE_NAME
                page.context.add_cookies([{
                    "name": key, "value": self.client.cookies[key].value,
                    "url": self.live_server_url,
                }])
                page.goto(self.live_server_url + reverse("wallet"))
                if width < 992:
                    page.locator(".navbar-toggler").first.click()
                page.locator("#bell.unread").click()
                first = page.locator(".notice").first
                first.wait_for()
                with page.expect_response(lambda r: r.status == 204):
                    if width < 992:
                        first.tap()
                    else:
                        first.hover()
                self.assertEqual(page.locator(".notice.unread").count(), 1)
                with page.expect_response(lambda r: r.status == 204):
                    page.locator("#read-all").click()
                self.assertEqual(page.locator("#bell.unread").count(), 0)
                page.close()
                browser.close()
            self.assertFalse(Notification.objects.filter(read=False))
