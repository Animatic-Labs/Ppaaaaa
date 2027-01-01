import threading
from wsgiref.simple_server import make_server

import pyotp
from cryptography.fernet import Fernet
from django.contrib.auth.models import User
from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.core.wsgi import get_wsgi_application
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from playwright.sync_api import sync_playwright

from cartoons.models import Cartoon
from .browser_afx import BrowserServer, Quiet
from .browser_smoke import launch
from .helpers import PNG_FRAME


@override_settings(
    TOTP_KEY=Fernet.generate_key().decode(),
    INTERNAL_IPS=[],
    ALLOWED_HOSTS=["127.0.0.1"],
    DEBUG=True,
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class FactorBrowser(TransactionTestCase):

    def test_mobile(self):
        User.objects.create_superuser(
            "owner", "owner@example.invalid", "test-pass"
        )
        owner = User.objects.create_user("test2fa", password="test-pass")
        cartoon = Cartoon(author=owner, title="Проверка")
        cartoon.frames_data = [PNG_FRAME]
        cartoon.save()
        app = StaticFilesHandler(get_wsgi_application())
        with make_server("127.0.0.1", 0, app, server_class=BrowserServer,
                         handler_class=Quiet) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.live_server_url = f"http://127.0.0.1:{server.server_port}"
                self.exercise(cartoon)
            finally:
                server.shutdown()
                thread.join()
        self.assertFalse(Cartoon.objects.filter(pk=cartoon.pk).exists())

    def exercise(self, cartoon):
        with sync_playwright() as pw:
            browser = launch(pw)
            try:
                self.check_owner_login(browser.new_page())
                page = browser.new_page(viewport={"width": 390, "height": 844})
                page.set_default_timeout(10000)
                errors = []
                page.on("response", lambda r: errors.append(r.url)
                        if r.status >= 500 else None)
                self.check_pages(page, cartoon)
                self.assertEqual(errors, [])
            finally:
                browser.close()

    def check_owner_login(self, page):
        base = self.live_server_url
        url = base + reverse("login")
        page.goto(url)
        page.fill("#id_username", "owner")
        page.fill("#id_password", "test-pass")
        with page.expect_response(
            lambda r: r.url == url and r.request.method == "POST"
        ) as result:
            page.click("button[type=submit].btn-success")
        response = result.value
        self.assertEqual(response.request.header_value("origin"), base)
        self.assertEqual(response.status, 302)
        page.close()

    def check_pages(self, page, cartoon):
        base = self.live_server_url
        page.goto(base + reverse("security"))
        page.fill("#id_username", "test2fa")
        page.fill("#id_password", "test-pass")
        page.click("button[type=submit].btn-success")
        page.fill("#password", "test-pass")
        page.click("button[value=start]")
        key = page.locator("details code").text_content()
        page.fill("#otp", pyotp.TOTP(key).now())
        page.click("button[value=confirm]")
        codes = page.locator("#codes").text_content().splitlines()
        self.assertEqual(len(codes), 10)
        with page.expect_download() as download:
            page.click("a[download]")
        self.assertEqual(download.value.path().read_text().splitlines(), codes)
        page.goto(base + reverse("detail", args=[cartoon.pk]))
        page.once("dialog", lambda dialog: dialog.accept())
        page.locator("#delete-cartoon-btn").evaluate("(el) => el.click()")
        page.fill("#dialog-otp", codes[0])
        page.click("#factor-dialog button[value=confirm]")
        page.wait_for_url(base + reverse("index"))
