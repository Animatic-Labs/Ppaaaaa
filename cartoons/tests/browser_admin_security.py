from datetime import timedelta
from unittest.mock import patch

import pyotp
from cryptography.fernet import Fernet
from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from playwright.sync_api import sync_playwright

from .browser_smoke import launch


@override_settings(
    STAFF_2FA_REQUIRED=True,
    TOTP_KEY=Fernet.generate_key().decode(),
    INTERNAL_IPS=[],
    SESSION_COOKIE_SECURE=False,
    CSRF_COOKIE_SECURE=False,
    ALLOWED_HOSTS=["127.0.0.1", "localhost"],
    PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"],
)
class AdminBrowser(StaticLiveServerTestCase):
    host = "127.0.0.1"

    def test_timeout(self):
        User.objects.create_superuser(
            "owner", "owner@example.invalid", "test-pass"
        )
        with sync_playwright() as pw:
            browser = launch(pw)
            try:
                self.exercise(browser)
            finally:
                browser.close()

    def exercise(self, browser):
        page = browser.new_page()
        page.set_default_timeout(7000)
        base = self.live_server_url
        admin = base + reverse("admin:index")
        security = base + reverse("security")
        page.goto(admin)
        page.fill("#id_username", "owner")
        page.fill("#id_password", "test-pass")
        page.click("button[type=submit].btn-success")
        secret = page.locator("details code").text_content()
        page.fill("#otp", pyotp.TOTP(secret).now())
        page.click("button[value=confirm]")
        codes = page.locator("#codes").text_content().splitlines()
        page.clock.install()
        page.goto(admin)
        page.locator("#admin-timeout").wait_for(state="attached")
        start = timezone.now()
        clock = "django.utils.timezone.now"
        with patch(clock, return_value=start + timedelta(minutes=29)):
            page.clock.fast_forward(29 * 60 * 1000)
            dialog = page.locator("#admin-timeout")
            dialog.wait_for(state="visible")
            dialog.locator("button[type=submit]").click()
            dialog.wait_for(state="hidden")
            page.get_by_text("Выйти из админки", exact=True).click()
            page.wait_for_url(security)
            page.get_by_text("Текущий сеанс", exact=True).wait_for()
            page.goto(admin)
            page.wait_for_url(base + reverse("confirm_admin"))
            page.fill("#otp", codes[0])
            page.click("form button.btn-success")
            page.wait_for_url(admin)
        context = browser.new_context(
            java_script_enabled=False,
            storage_state=page.context.storage_state(),
        )
        offline = context.new_page()
        with patch(clock, return_value=start + timedelta(hours=1)):
            offline.goto(admin)
            self.assertEqual(offline.url, base + reverse("confirm_admin"))
            offline.goto(security)
            self.assertEqual(offline.url, security)
        context.close()
