"""Opt-in end-to-end check with the pinned editor and player."""
import threading
import uuid
from wsgiref.simple_server import make_server

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.core.wsgi import get_wsgi_application
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from playwright.sync_api import sync_playwright

from cartoons import daily_themes as daily, leaves
from cartoons.models import Cartoon, DailyEntry
from .browser_afx import BrowserServer, Quiet
from .browser_smoke import launch
from .helpers import PNG_FRAME


@override_settings(DEBUG=True, INTERNAL_IPS=[], ALLOWED_HOSTS=["127.0.0.1"])
class DailyThemeBrowser(TransactionTestCase):
    def test_editor_and_entry(self):
        owner = User.objects.create_user("daily-browser")
        leaves.transfer(owner, 500, "award", "Тест")
        theme = daily.propose(owner, "Кот запускает воздушный змей", 0,
                              uuid.uuid4())
        daily.review(theme.pk, "approve")
        daily.advance()
        cartoon = Cartoon(author=owner, title="Мульт для конкурса")
        cartoon.frames_data = [PNG_FRAME] * 10
        cartoon.save()
        self.client.force_login(owner)
        app = StaticFilesHandler(get_wsgi_application())
        # Serial requests avoid sharing an in-memory SQLite connection
        # concurrently between player frame requests and the entry POST.
        with make_server("127.0.0.1", 0, app, server_class=BrowserServer,
                         handler_class=Quiet) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = f"http://127.0.0.1:{server.server_port}"
                self.exercise(base, theme, cartoon)
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(DailyEntry.objects.get().cartoon_id, cartoon.pk)
        self.assertEqual(leaves.balance(owner), 250)

    def exercise(self, base, theme, cartoon):
        with sync_playwright() as pw:
            browser = launch(pw)
            try:
                self.check_pages(browser, base, theme, cartoon)
            finally:
                browser.close()

    def check_pages(self, browser, base, theme, cartoon):
        context = browser.new_context(reduced_motion="reduce")
        cookie_name = settings.SESSION_COOKIE_NAME
        context.add_cookies([{
            "name": cookie_name, "value": self.client.cookies[
                cookie_name
            ].value, "url": base,
        }])
        page = context.new_page()
        page.set_default_timeout(15000)
        page.goto(base + reverse("editor_create"))
        panel = page.locator(".daily-theme-panel")
        panel.wait_for(state="visible")
        self.assertIn(theme.title, panel.inner_text())
        self.assertTrue(panel.locator("h2").is_visible())
        self.assertTrue(panel.evaluate(
            "el => el.parentElement.firstElementChild === el"
        ))
        panel.get_by_role("link", name="Повысить").click()
        page.locator("#id_amount").fill("250")
        page.get_by_role("button", name="Пожертвовать листики").click()
        page.get_by_text("2250", exact=False).first.wait_for()
        page.goto(base + reverse("detail", args=[cartoon.pk]))
        actions = page.locator("#cartoon-actions")
        submit = actions.get_by_text("Отправить на тему дня", exact=True)
        self.assertEqual(submit.count(), 1)
        self.assertFalse(submit.is_visible())
        actions.get_by_role("button", name="Действия с мультом").click()
        self.assertTrue(actions.get_by_role(
            "link", name="Установить на козырное место",
        ).is_visible())
        submit.click()
        page.get_by_text("Мульт отправлен на тему дня").wait_for()
        self.assertTrue(page.locator(".daily-theme-card").is_visible())
        page.get_by_role("link", name=f"Тема дня: {theme.title}").click()
        card = page.locator(".cartoon-card.daily-theme-card")
        card.wait_for()
        self.assertEqual(card.evaluate(
            "el => getComputedStyle(el).borderTopColor"
        ), "rgb(70, 185, 238)")
        context.close()
