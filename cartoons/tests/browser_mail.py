from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import Client, override_settings
from django.urls import reverse
from playwright.sync_api import expect, sync_playwright

from cartoons.models import Cartoon, Letter
from cartoons.notifications import notify
from .browser_smoke import launch


@override_settings(
    STATIC_URL="/static/", ALLOWED_HOSTS=["localhost", "testserver"],
    INTERNAL_IPS=[], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False,
)
class MailBrowser(StaticLiveServerTestCase):
    def test_mail(self):
        owner = User.objects.create_user("artist")
        actor = User.objects.create_user("reader")
        self.client.force_login(owner)
        Cartoon.objects.create(author=actor, title="Funny")
        notify(owner.pk, "gift", actor, message="test")
        Letter.objects.create(sender=actor, recipient=owner, body="Hello")
        other = Client()
        other.force_login(actor)
        with sync_playwright() as pw:
            browser = launch(pw)
            page = browser.new_page(viewport={"width": 1280, "height": 780})
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            key = settings.SESSION_COOKIE_NAME
            page.context.add_cookies([{
                "name": key, "value": self.client.cookies[key].value,
                "url": self.live_server_url,
            }])
            page.goto(self.live_server_url + reverse("mail"))
            expect(page.locator("#letter-count")).to_have_text("1")
            expect(page.locator("#bell-count")).to_have_text("1")
            page.fill("#peer", "read")
            page.click("#peer-results a")
            expect(page.locator("#letters")).to_contain_text("Hello")
            expect(page.locator("#letter-count")).to_have_text("")
            page.fill("#compose textarea", "My draft")
            second = browser.new_page()
            second.context.add_cookies([{
                "name": key, "value": other.cookies[key].value,
                "url": self.live_server_url,
            }])
            second.goto(
                self.live_server_url + reverse("mail") + f"?peer={owner.pk}"
            )
            second.fill("#compose textarea", "New")
            second.click("#compose button[value=send]")
            expect(page.locator("#letters")).to_contain_text(
                "New", timeout=12000
            )
            page.fill("#cartoon", "Fun")
            page.click("#cartoon-results button")
            page.click("#compose button[value=send]")
            expect(page.locator(".mine")).to_contain_text("My draft")
            expect(page.locator(".mine")).to_contain_text("Funny")
            page.set_viewport_size({"width": 375, "height": 780})
            self.assertTrue(page.evaluate(
                "document.body.scrollWidth <= window.innerWidth"
            ))
            self.assertFalse(errors)
            browser.close()
