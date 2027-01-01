from datetime import timedelta
from unittest.mock import patch

import pyotp
from cryptography.fernet import Fernet
from django.contrib.auth.models import Group, User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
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
        owner = User.objects.create_superuser(
            "owner", "owner@example.invalid", "test-pass"
        )
        with sync_playwright() as pw:
            browser = launch(pw)
            try:
                page = browser.new_context().new_page()
                codes = self.enroll(page)
                self.exercise(page, codes)
            finally:
                browser.close()
        self.assertFalse(Group.objects.filter(name="expired").exists())
        call_command("reset_2fa", owner.pk, username=owner.username)
        with sync_playwright() as pw, launch(pw) as browser:
            page = browser.new_page()
            renewed = self.enroll(page)
            self.assertTrue(set(codes).isdisjoint(renewed))
            page.goto(self.live_server_url + reverse("admin:index"))
            page.locator("#admin-timeout").wait_for(state="attached")

    def enroll(self, page):
        page.set_default_timeout(7000)
        page.goto(self.live_server_url + reverse("admin:index"))
        page.fill("#id_username", "owner")
        page.fill("#id_password", "test-pass")
        page.click("button[type=submit].btn-success")
        secret = page.locator("details code").text_content()
        page.fill("#otp", pyotp.TOTP(secret).now())
        page.click("button[value=confirm]")
        return page.locator("#codes").text_content().splitlines()

    def exercise(self, page, codes):
        base = self.live_server_url
        admin = base + reverse("admin:index")
        security = base + reverse("security")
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
            other = page.context.new_page()
            other.goto(admin)
            other.locator("#admin-timeout").wait_for(state="attached")
            page.get_by_text("Выйти из админки", exact=True).click()
            page.wait_for_url(security)
            page.get_by_text("Текущий сеанс", exact=True).wait_for()
            other.reload()
            other.wait_for_url(base + reverse("confirm_admin"))
            page.goto(admin)
            page.wait_for_url(base + reverse("confirm_admin"))
            page.fill("#otp", codes[0])
            page.click("form button.btn-success")
            page.wait_for_url(admin)
            other.goto(base + reverse("admin:auth_group_add"))
            other.fill("#id_name", "expired")
        context = page.context.browser.new_context(
            java_script_enabled=False,
            storage_state=page.context.storage_state(),
        )
        offline = context.new_page()
        with patch(clock, return_value=start + timedelta(hours=1)):
            other.click('input[name="_save"]')
            other.wait_for_url(base + reverse("confirm_admin"))
            offline.goto(admin)
            self.assertEqual(offline.url, base + reverse("confirm_admin"))
            offline.goto(security)
            self.assertEqual(offline.url, security)
        context.close()
