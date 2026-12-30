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
    def track_interval(self, page):
        page.add_init_script("""
            const now = Date.now;
            window.offset = 0;
            Date.now = () => now() + window.offset;
            const later = window.setTimeout;
            window.setTimeout = (fn, ms, ...args) => {
                if (fn.name === "poll") window.interval = ms;
                return later(fn, ms, ...args);
            };
        """)

    def test_mail(self):
        owner = User.objects.create_user("artist")
        actor = User.objects.create_user("reader")
        self.client.force_login(owner)
        movie = Cartoon.objects.create(
            author=owner, title="Funny", preview="funny.gif"
        )
        Letter.objects.bulk_create([
            Letter(sender=actor, recipient=owner, body=str(i), read=True)
            for i in range(65)
        ])
        reader = User.objects.create_user("longhistory")
        history = Client()
        history.force_login(reader)
        Letter.objects.bulk_create([
            Letter(sender=actor, recipient=reader, body=f"Msg {i}")
            for i in range(65)
        ])
        notify(owner.pk, "gift", actor, message="test")
        Letter.objects.create(
            sender=actor, recipient=owner,
            body="Hello", cartoon=movie,
        )
        other = Client()
        other.force_login(actor)
        with sync_playwright() as pw:
            browser = launch(pw)
            context = browser.new_context(
                viewport={"width": 1280, "height": 780}
            )
            page = context.new_page()
            self.track_interval(page)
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
            twin = context.new_page()
            twin.goto(page.url)
            polls = []
            page.context.on(
                "request",
                lambda req: polls.append(req.url) if "poll=1" in req.url
                else None,
            )
            second = browser.new_page()
            second.context.add_cookies([{
                "name": key, "value": other.cookies[key].value,
                "url": self.live_server_url,
            }])
            second.goto(
                self.live_server_url + reverse("mail") + f"?peer={owner.pk}"
            )
            second.fill("#draft", "New")
            expect(page.locator("#typing")).to_have_text("печатает")
            expect(twin.locator("#typing")).to_have_text("печатает")
            self.assertEqual(len(polls), 1)
            page.wait_for_function(
                "window.interval === 1500", timeout=2500
            )
            second.press("#draft", "Shift+Enter")
            second.keyboard.type("line")
            second.press("#draft", "Enter")
            expect(page.locator("#typing")).to_be_empty()
            expect(page.locator("#letters")).to_contain_text(
                "New", timeout=12000
            )
            expect(twin.locator("#letters")).to_contain_text("New")
            twin.close()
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
            second.close()
            mobile = browser.new_page(is_mobile=True, has_touch=True)
            mobile.context.add_cookies(page.context.cookies())
            mobile.goto(page.url)
            mobile.fill("#draft", "one")
            mobile.press("#draft", "Enter")
            mobile.keyboard.type("two")
            body = mobile.locator("#compose textarea")
            expect(body).to_have_value("one\ntwo")
            mobile.close()
            page.reload()
            letters = page.locator("#letters article")
            expect(letters).to_have_count(30)
            box = page.locator("#letters")
            box.evaluate("el => el.scrollTop = 0")
            expect(letters).to_have_count(60)
            self.assertGreater(box.evaluate("el => el.scrollTop"), 0)
            page.context.add_cookies([{
                "name": key, "value": history.cookies[key].value,
                "url": self.live_server_url,
            }])
            page.goto(
                self.live_server_url + reverse("mail") + f"?peer={actor.pk}"
            )
            expect(letters.first).to_contain_text("Msg 0")
            expect(letters).to_have_count(30)
            box.evaluate("el => el.scrollTop = el.scrollHeight")
            expect(letters).to_have_count(60)
            box.evaluate("el => el.scrollTop = el.scrollHeight")
            expect(letters).to_have_count(65)
            expect(letters.last).to_contain_text("Msg 64")
            self.assertFalse(errors)
            browser.close()

    def test_intervals(self):
        owner = User.objects.create_user("writer")
        actor = User.objects.create_user("artist")
        self.client.force_login(owner)
        Letter.objects.create(sender=owner, recipient=actor, body="hi")
        with sync_playwright() as pw:
            browser = launch(pw)
            page = browser.new_page()
            key = settings.SESSION_COOKIE_NAME
            page.context.add_cookies([{
                "name": key, "value": self.client.cookies[key].value,
                "url": self.live_server_url,
            }])
            self.track_interval(page)
            page.goto(
                self.live_server_url + reverse("mail") + f"?peer={actor.pk}"
            )
            self.assertEqual(page.evaluate("window.interval"), 2000)
            for age, delay in [(61, 5000), (301, 15000)]:
                page.evaluate("""age => {
                    window.offset = age * 1000;
                    document.dispatchEvent(new Event("visibilitychange"));
                }""", age)
                page.wait_for_function(
                    "ms => window.interval === ms", arg=delay, timeout=5000
                )
            page.fill("#draft", "Hi")
            self.assertEqual(page.evaluate("window.interval"), 2000)
            browser.close()
