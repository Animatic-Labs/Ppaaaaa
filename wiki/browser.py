"""Проверка редактора на изолированной тестовой базе в Chrome."""

from io import BytesIO

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from PIL import Image
from playwright.sync_api import sync_playwright

from cartoons.models import Cartoon
from .models import Page


@override_settings(DEBUG=True, INTERNAL_IPS=[], RATE_LIMIT_ENABLED=False)
class WikiBrowser(StaticLiveServerTestCase):
    host = "127.0.0.1"

    def test_home(self):
        staff = User.objects.create_user("WikiAuthor", is_staff=True)
        self.client.force_login(staff)
        cartoon = Cartoon.objects.create(title="Мой мульт")
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="chrome")
            context = browser.new_context()
            name = settings.SESSION_COOKIE_NAME
            context.add_cookies(
                [
                    {
                        "name": name,
                        "value": self.client.cookies[name].value,
                        "url": self.live_server_url,
                    }
                ]
            )
            page = context.new_page()
            page.set_default_timeout(7000)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            try:
                page.goto(self.live_server_url + "/wiki/edit")
                page.click("#cookieBannerOk")
                page.wait_for_selector("#publish:enabled")
                page.click("#md")
                page.fill("#source", "## Начало\n\nТекст @WikiAuthor")
                page.locator("#state").filter(
                    has_text="Сохранено"
                ).wait_for()
                page.reload()
                page.wait_for_selector("#publish:enabled")
                page.locator(".ProseMirror h2").wait_for()
                page.locator(".ProseMirror p").click()
                page.keyboard.press("Control+End")
                image = BytesIO()
                Image.new("RGB", (40, 30), "green").save(image, "PNG")
                page.click('[title="Изображение"]')
                page.set_input_files(
                    "#photo input[type=file]",
                    {
                        "name": "frame.png",
                        "mimeType": "image/png",
                        "buffer": image.getvalue(),
                    },
                )
                page.fill("#alt", "Зелёный кадр")
                page.click("#put")
                page.locator('#editor img[alt="Зелёный кадр"]').wait_for()
                page.click("#md")
                self.assertIn("wiki-file:", page.input_value("#source"))
                page.click("#visual")
                page.locator(".ProseMirror p").click()
                page.keyboard.press("Control+End")
                page.click('[title="Вставить мульт"]')
                page.locator("#insert input").first.fill(str(cartoon.pk))
                page.click("#insert .primary")
                page.locator("#editor .cartoon-card").first.wait_for()
                page.click("#publish")
                page.wait_for_url(self.live_server_url + "/wiki")
                page.locator("article .cartoon-card").first.wait_for()
                page.locator('article img[alt="Зелёный кадр"]').wait_for()
                self.assertEqual(
                    page.locator(
                        "article .username-link"
                    ).first.inner_text(),
                    "WikiAuthor",
                )
                page.fill("#comment-text", "@Wiki")
                page.locator(".comment-mentions button").first.click()
                page.keyboard.insert_text("привет")
                page.locator("#submit-comment-btn").first.click()
                page.locator(
                    ".comment-text-clamp .username-link"
                ).first.wait_for()
                page.goto(self.live_server_url + "/wiki/special/create")
                page.wait_for_selector("#publish:enabled")
                page.fill('#send input[name="title"]', "Статья")
                page.click("#md")
                page.fill("#source", "Проверка [[Главная]]")
                page.click("#publish")
                page.locator("article a").first.wait_for()
                self.assertIn("Статья", page.inner_text(".wiki h1"))
                page.set_viewport_size({"width": 390, "height": 844})
                self.assertTrue(
                    page.evaluate("document.body.scrollWidth <= innerWidth")
                )
            finally:
                browser.close()
                self.assertEqual(errors, [])
        self.assertIn("Начало", Page.objects.get(home=True).live.text)
