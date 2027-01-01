import tempfile

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from playwright.sync_api import sync_playwright

from cartoons.models import Cartoon

from .browser_smoke import draw_stroke, launch


@override_settings(
    INTERNAL_IPS=[],
    SESSION_COOKIE_SECURE=False,
    CSRF_COOKIE_SECURE=False,
    ALLOWED_HOSTS=["127.0.0.1", "localhost"],
)
class PinnedBrowser(StaticLiveServerTestCase):
    host = "127.0.0.1"

    def test_publish_watch_edit(self):
        author = User.objects.create_user("artist")
        self.client.force_login(author)
        name = settings.SESSION_COOKIE_NAME
        base = self.live_server_url
        cookie = self.client.cookies[name].value
        with tempfile.TemporaryDirectory() as media, self.settings(
            MEDIA_ROOT=media,
        ), sync_playwright() as pw, launch(pw) as browser:
            page = browser.new_page()
            page.set_default_timeout(30000)
            page.context.add_cookies([
                {"name": name, "value": cookie, "url": base},
            ])
            page.goto(base + reverse("editor_create"))
            editor = "animate-fx:not([inert]) #save-btn"
            page.wait_for_selector(editor)
            if page.locator("#cookieBannerOk").is_visible():
                page.click("#cookieBannerOk")
            draw_stroke(page)
            page.click("#save-btn")
            page.fill("#modal-title", "Created")
            page.click("#confirm-save")
            page.wait_for_url("**/cartoon/*/")
            page.locator("#frame-display").wait_for(state="visible")
            pk = int(page.url.rstrip("/").split("/")[-1])
            page.wait_for_function(
                'document.querySelector("panetix-player").currentFrame === 0'
            )
            edit = base + reverse("editor_edit", args=[pk])
            self.assertEqual(page.goto(edit).status, 200)
            self.assertEqual(page.url, edit)
            page.wait_for_selector(editor)
            page.click("#save-btn")
            page.fill("#modal-title", "Edited")
            page.click("#confirm-save")
            page.wait_for_url(base + reverse("detail", args=[pk]))
            page.locator("#frame-display").wait_for(state="visible")
        self.assertEqual(Cartoon.objects.get(author=author).title, "Edited")
