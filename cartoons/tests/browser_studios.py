from concurrent.futures import ThreadPoolExecutor

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from playwright.sync_api import sync_playwright

from cartoons.leaves import transfer
from .browser_smoke import launch


def seed_history(u):
    from cartoons.models import Cartoon, Studio
    from cartoons.studios import log, published

    studio = Studio.objects.get(name="Коты")
    log(studio, None, "Событие", "history")
    c = Cartoon.objects.create(
        title="Наш мульт", author=u, studio=studio,
        preview="test.gif",
    )
    published(c)
    return c


@override_settings(
    STATIC_URL="/static/", ALLOWED_HOSTS=["localhost", "testserver"],
    INTERNAL_IPS=[], SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False,
)
class StudioBrowser(StaticLiveServerTestCase):
    def test_mobile(self):
        u = User.objects.create_user("artist")
        transfer(u, 10000, "award", "Приз")
        self.client.force_login(u)
        with sync_playwright() as pw:
            browser = launch(pw)
            page = browser.new_page(viewport={"width": 375, "height": 780})
            page.set_default_timeout(10000)
            name = settings.SESSION_COOKIE_NAME
            page.context.add_cookies([{
                "name": name, "value": self.client.cookies[name].value,
                "url": self.live_server_url,
            }])
            page.goto(self.live_server_url + reverse("studios"))
            page.get_by_text("Создать студию", exact=True).click()
            page.locator("main input[name=name]").fill("Коты")
            page.locator("button[value=create]").click()
            page.get_by_role("heading", name="Коты").wait_for()
            page.get_by_text("Чат студии").click()
            page.locator("#draft").first.fill("Привет!")
            page.locator("button[value=chat]").click()
            page.get_by_text("Привет!", exact=True).wait_for()
            page.get_by_text("Управление", exact=True).click()
            page.locator('a[href="?tab=rules"]').click()
            page.locator(".rule-help").first.focus()
            page.locator('[role="tooltip"]').first.wait_for()
            self.assertTrue(page.evaluate(
                "document.documentElement.scrollWidth <= innerWidth"
            ))
            page.get_by_text("Страница студии", exact=True).first.click()
            page.get_by_text("Управление студией", exact=True).wait_for()
            with ThreadPoolExecutor(max_workers=1) as pool:
                c = pool.submit(seed_history, u).result()
            page.locator('a[href="?tab=team"]').click()
            avatar = page.locator(".studio-line img")
            self.assertEqual(avatar.bounding_box()["width"], 50)
            page.locator('a[href="?tab=history"]').click()
            icons = page.locator(".studio-line :is(img, svg)")
            self.assertEqual(icons.count(), 3)
            for icon in icons.all():
                self.assertEqual(icon.bounding_box()["width"], 50)
            link = reverse("detail", args=[c.pk])
            links = page.locator(f'.studio-line a[href="{link}"]')
            self.assertEqual(links.count(), 2)
            self.assertEqual(links.last.inner_text(), c.title)
            page.get_by_text("Избранное", exact=True).last.click()
            page.set_viewport_size({"width": 1280, "height": 800})
            self.assertEqual(page.locator("#userDropdown img").count(), 0)
            page.locator("#userDropdown").click()
            accounts = page.locator("#userDropdown + ul button[name=studio]")
            self.assertEqual(accounts.count(), 2)
            self.assertEqual(accounts.locator("img").count(), 0)
            page.locator("#userDropdown + ul button[name=studio]").last.click()
            self.assertIn("Коты", page.locator("#userDropdown").inner_text())
            self.assertEqual(page.locator("#userDropdown img").count(), 0)
            mail = self.live_server_url + reverse("mail")
            page.goto(mail)
            page.locator("#dialogs").wait_for()
            self.assertIn("&member=", page.url)
            page.locator("#userDropdown").click()
            accounts.first.click()
            page.wait_for_url(mail)
            page.locator("#mail[data-owner]").wait_for()
            page.locator('#dialogs a[href*="room="]').first.click()
            page.locator("#compose button[value=chat]").wait_for()
            page.locator("#userDropdown").click()
            accounts.last.click()
            page.wait_for_url(mail + "?studio=*&member=")
            self.assertEqual(page.locator("button[value=chat]").count(), 0)
            browser.close()
