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
        movie = Cartoon.objects.create(
            author=owner, title="Funny", preview="funny.gif"
        )
        notify(owner.pk, "gift", actor, message="test")
        Letter.objects.create(
            sender=actor, recipient=owner,
            body="Hello", cartoon=movie,
        )
        other = Client()
        other.force_login(actor)
        with sync_playwright() as pw:
            browser = launch(pw)
            page = browser.new_page(viewport={"width": 1280, "height": 780})
            page.route("**/funny.gif", lambda route: route.fulfill(
                content_type="image/gif",
                body=bytes.fromhex(
                    "47494638396101000100800000000000ffffff"
                    "2c00000000010001000002024401003b"
                ),
            ))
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
            page.fill("#draft", "My draft")
            second = browser.new_page()
            second.context.add_cookies([{
                "name": key, "value": other.cookies[key].value,
                "url": self.live_server_url,
            }])
            second.goto(
                self.live_server_url + reverse("mail") + f"?peer={owner.pk}"
            )
            second.fill("#draft", "New")
            second.click("#compose button[value=send]")
            expect(page.locator("#letters")).to_contain_text(
                "New", timeout=12000
            )
            expect(page.locator("#dialogs img")).to_have_count(1)
            avatar = page.locator("#conversation header img")
            expect(avatar).to_be_visible()
            expect(page.locator(".letter-text img")).to_have_count(1)
            for _ in range(2):
                page.get_by_text("Вставить мульт", exact=True).click()
                page.locator("#compose button img").click()
            expect(page.locator("#draft img")).to_have_count(2)
            page.click("#compose button[value=send]")
            expect(page.locator(".mine")).to_contain_text("My draft")
            expect(page.locator(".mine .letter-text img")).to_have_count(2)
            path = reverse("detail", args=[movie.pk])
            page.fill("#draft", " ".join([path] * 6))
            expect(page.locator("#draft img")).to_have_count(5)
            page.click("#compose button[value=send]")
            expect(page.locator(".mine").last.locator("img[data-link]")) \
                .to_have_count(5)
            page.set_viewport_size({"width": 375, "height": 780})
            self.assertTrue(page.evaluate(
                "document.body.scrollWidth <= window.innerWidth"
            ))
            self.assertFalse(errors)
            browser.close()
