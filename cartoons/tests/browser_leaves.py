from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import Client, override_settings
from django.urls import reverse
from playwright.sync_api import sync_playwright

from cartoons import leaves
from cartoons.models import Cartoon
from .browser_smoke import launch


@override_settings(
    STATIC_URL="/static/", ALLOWED_HOSTS=["localhost", "testserver"],
    INTERNAL_IPS=[], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False,
)
class LeafBrowser(StaticLiveServerTestCase):
    @staticmethod
    def isolate_share(page):
        # LiveServer shares one in-memory SQLite connection across threads.
        page.route("**/comments/**", lambda route: route.abort())

    def test_gift_and_share(self):
        artist = User.objects.create_user("artist")
        reader = User.objects.create_user("reader")
        item = Cartoon.objects.create(author=artist, title="Лес")
        leaves.transfer(artist, 30, "award", "Приз")
        self.client.force_login(artist)
        second = Client()
        second.force_login(reader)
        with sync_playwright() as pw:
            browser = launch(pw)
            page = browser.new_page(viewport={"width": 375, "height": 780})
            self.isolate_share(page)
            page.set_default_timeout(6000)

            def login(client):
                key = settings.SESSION_COOKIE_NAME
                page.context.add_cookies([{
                    "name": key, "value": client.cookies[key].value,
                    "url": self.live_server_url,
                }])

            login(self.client)
            page.goto(self.live_server_url + reverse("wallet"))
            page.locator("#gift summary").click()
            page.locator("#gift [name=find]").fill("read")
            page.locator("#gift [method=get] button").click()
            page.locator("#gift select").wait_for()
            page.locator("#gift [name=amount]").fill("10")
            page.locator("#gift textarea").fill("Спасибо!")
            page.locator("#gift [method=post] button").click()
            page.locator("button[name=confirm]").click()
            page.get_by_text("Подарок для reader отправлен.").wait_for()
            path = reverse("detail", args=[item.pk])
            page.goto(self.live_server_url + path, wait_until="networkidle")
            url = page.locator("#share").get_attribute("data-url")
            login(second)
            with page.expect_response(
                lambda r: "/leaves/share/" in r.url,
            ) as response:
                query = url.split("?")[1]
                page.goto(self.live_server_url + path + "?" + query)
            page.wait_for_load_state("networkidle")
            self.assertEqual(response.value.status, 204)
            page.goto(self.live_server_url + reverse("wallet"))
            page.get_by_text("Спасибо!").first.wait_for()
            browser.close()
        self.assertEqual(leaves.balance(artist), 120)
        self.assertEqual(leaves.balance(reader), 10)

    def test_guest_share(self):
        artist = User.objects.create_user("artist")
        item = Cartoon.objects.create(author=artist, title="Лес")
        self.client.force_login(artist)
        path = self.live_server_url + reverse("detail", args=[item.pk])
        with sync_playwright() as pw:
            browser = launch(pw)
            page = browser.new_page()
            key = settings.SESSION_COOKIE_NAME
            page.context.add_cookies([{
                "name": key, "value": self.client.cookies[key].value,
                "url": self.live_server_url,
            }])
            self.isolate_share(page)
            page.goto(path, wait_until="networkidle")
            link = page.locator("#share").get_attribute("data-url")
            url = path + "?" + link.split("?")[1]
            page.context.clear_cookies(name=key)
            page.goto(url, wait_until="networkidle")
            page.goto(self.live_server_url + reverse("treasury"))
            history = page.locator("main").first.inner_text()
            self.assertNotIn("Награда за репост", history)
            guest = browser.new_page()
            self.isolate_share(guest)
            guest.goto(url, wait_until="networkidle")
            guest.goto(self.live_server_url + reverse("treasury"))
            guest.get_by_text("Награда за репост", exact=False).first.wait_for(
                timeout=5000,
            )
            browser.close()
        self.assertEqual(leaves.balance(artist), 100)

    def test_issue(self):
        admin = User.objects.create_superuser("treasurer")
        self.client.force_login(admin)
        with sync_playwright() as pw:
            browser = launch(pw)
            page = browser.new_page()
            name = settings.SESSION_COOKIE_NAME
            page.context.add_cookies([{
                "name": name, "value": self.client.cookies[name].value,
                "url": self.live_server_url,
            }])
            page.goto(self.live_server_url + "/leaves/")
            self.assertTrue(page.locator(
                'img[alt="Листики"]').evaluate("img => img.naturalWidth > 0"))
            wallet = page.locator('.navbar a[href="/leaves/"]')
            account = page.locator("#userDropdown")
            self.assertLess(
                wallet.bounding_box()["x"], account.bounding_box()["x"],
            )
            page.get_by_role("link", name="Казна").click()
            page.locator('[name="amount"]').fill("7500")
            page.locator('[name="reason"]').fill("Начальный выпуск")
            page.get_by_role("button", name="Изменить объём выпуска").click()
            page.get_by_text("Начальный выпуск").wait_for()
            self.assertIn("7500", page.locator("h1").inner_text())
            icon = page.locator('strong + img[alt="листиков"]')
            self.assertTrue(icon.evaluate("""img => img.naturalWidth > 0 &&
                img.src === document.querySelector('img[alt="Листики"]').src &&
                img.getBoundingClientRect().left >=
                img.previousElementSibling.getBoundingClientRect().right"""))
            page.set_viewport_size({"width": 375, "height": 780})
            self.assertTrue(page.evaluate(
                "document.documentElement.scrollWidth <= innerWidth"))
            browser.close()
