"""Run with manage.py test cartoons.tests.browser_drafts and TEST_BROWSER."""

from tempfile import TemporaryDirectory
import base64
from pathlib import Path
from io import BytesIO

from PIL import Image
from django.conf import settings
from django.contrib.auth.models import User

from threading import Thread
from wsgiref.simple_server import make_server

from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.core.wsgi import get_wsgi_application
from django.test import TransactionTestCase, override_settings
from .browser_afx import BrowserServer, Quiet
from django.urls import reverse
from playwright.sync_api import expect, sync_playwright

from cartoons.models import Cartoon
from .browser_smoke import draw_stroke, expect_frames, launch
from cartoons.management.commands.runlocal import LocalHandler


@override_settings(
    DEBUG=True,
    INTERNAL_IPS=[],
    ALLOWED_HOSTS=["127.0.0.1"],
    STATIC_URL="/static/",
)
class DraftBrowserTests(TransactionTestCase):
    # Serialize requests sharing the in-memory SQLite connection.
    static_handler = StaticFilesHandler

    def setUp(self):
        app = self.static_handler(get_wsgi_application())
        server = self.enterContext(
            make_server(
                "127.0.0.1",
                0,
                app,
                server_class=BrowserServer,
                handler_class=Quiet,
            )
        )
        self.live_server_url = f"http://127.0.0.1:{server.server_port}"
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    working = False

    def ready(self, page):
        expected = (
            self.working
            or (
                Path(settings.BASE_DIR)
                / "components/AnimateFX/web/animate-fx.js"
            ).is_file()
        )
        expect(page.locator("animate-fx")).to_have_count(int(expected))
        if expected:
            expect(page.locator("animate-fx")).not_to_have_attribute(
                "inert", ""
            )
        expect(page.locator(".editor-left")).not_to_have_attribute(
            "inert", ""
        )

    def test_guest_recovery(self):
        with (
            TemporaryDirectory() as root,
            self.settings(MEDIA_ROOT=root),
            sync_playwright() as pw,
            launch(pw) as browser,
        ):
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("dialog", lambda dialog: dialog.accept())
            url = self.live_server_url + reverse("editor_create")
            page.goto(url)
            self.ready(page)
            draw_stroke(page)
            expect(page.locator("#draft-status")).to_have_text(
                "Сохранено в браузере"
            )
            page.reload()
            page.locator("#draft-picker form button").click(timeout=15000)
            for count in range(2, 16):
                page.locator("#add-frame").click()
                expect_frames(page, count, count - 1)
            draw_stroke(page)
            canvas = page.locator("#draw-canvas")
            last = canvas.evaluate("c => c.toDataURL()")
            self.assertTrue(last and last.startswith("data:image/png"))
            page.locator("#save-btn").click()
            page.locator("#modal-title").fill("Test 15")
            page.route(url, lambda route: route.abort(), times=1)
            page.locator("#confirm-save").click()
            expect(page.locator("#save-error")).to_be_visible()
            page.reload()
            expect(page.locator("#draft-list .btn-primary")).to_have_count(2)
            page.get_by_role("button", name="Test 15", exact=False).click(
                timeout=15000
            )
            expect_frames(page, 15, 14)
            page.locator("#save-btn").click()
            expect(page.locator("#modal-title")).to_have_value("Test 15")
            expect(page.locator(".frame-thumb.current")).to_have_attribute(
                "data-index", "14"
            )
            self.assertEqual(canvas.evaluate("c => c.toDataURL()"), last)
            page.route(
                url,
                lambda route: route.fulfill(
                    json={
                        "verified_frames": 14,
                        "redirect_url": "/",
                    }
                ),
                times=1,
            )
            page.locator("#confirm-save").click()
            expect(page.locator("#save-error")).to_contain_text(
                "Не удалось опубликовать"
                if page.locator("animate-fx").count()
                else "не подтвердил"
            )
            page.reload()
            page.get_by_role("button", name="Test 15", exact=False).click(
                timeout=15000
            )
            expect_frames(page, 15, 14)
            page.locator("#save-btn").click()
            page.locator("#confirm-save").click()
            page.wait_for_url(lambda value: value != url, timeout=45000)
            page.goto(url)
            expect_frames(page, 1, 0)
            expect(page.locator("#draft-list .btn-primary")).to_have_count(1)
            expect(page.locator("#draft-list")).not_to_contain_text("Test 15")
            self.assertFalse(errors, errors)
        self.assertEqual(
            len(Cartoon.objects.get(title="Test 15").frames_data), 15
        )

    def test_edit_uploads_only_changed_png_and_retries(self):
        artist = User.objects.create_user("test-artist")
        self.client.force_login(artist)
        buf = BytesIO()
        Image.new("RGBA", (3000, 2000)).save(buf, "PNG")
        frame = (
            "data:image/png;base64,"
            + base64.b64encode(buf.getvalue()).decode()
        )
        item = Cartoon.objects.create(
            author=artist, title="Test", frames_data=[frame] * 3
        )
        original = list(
            item.frame_rows.order_by("position").values_list("pk", flat=True)
        )
        with (
            TemporaryDirectory() as root,
            self.settings(MEDIA_ROOT=root),
            sync_playwright() as pw,
            launch(pw) as browser,
        ):
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.context.add_cookies(
                [
                    {
                        "name": settings.SESSION_COOKIE_NAME,
                        "value": self.client.cookies[
                            settings.SESSION_COOKIE_NAME
                        ].value,
                        "url": self.live_server_url,
                    }
                ]
            )
            attempts = []

            def intercept(route):
                body = route.request.post_data_buffer or b""
                if b'name="png"' in body:
                    attempts.append(body)
                    if len(attempts) == 1:
                        return route.abort()
                route.continue_()

            page.route(
                self.live_server_url + reverse("editor_upload"), intercept
            )
            edit = self.live_server_url + reverse(
                "editor_edit", args=[item.pk]
            )
            detail = self.live_server_url + reverse("detail", args=[item.pk])
            page.goto(edit)
            self.ready(page)
            draw_stroke(page)
            page.locator("#save-btn").click()
            page.locator("#confirm-save").click()
            page.wait_for_url(detail, timeout=45000)
            self.assertEqual(len(attempts), 2)
            self.assertTrue(
                all(
                    b"image/png" in data and b"base64," not in data
                    for data in attempts
                )
            )
            page.goto(edit)
            self.ready(page)
            page.locator("#save-btn").click()
            page.locator("#modal-title").fill("Title only")
            page.locator("#confirm-save").click()
            page.wait_for_url(detail, timeout=45000)
            self.assertEqual(len(attempts), 2)
            page.close()
        item.refresh_from_db()
        self.assertEqual(item.title, "Title only")
        after = list(
            item.frame_rows.order_by("position").values_list("pk", flat=True)
        )
        self.assertNotEqual(original[0], after[0])
        self.assertEqual(original[1:], after[1:])


class WorkingDraftBrowserTests(DraftBrowserTests):
    working = True

    @staticmethod
    def static_handler(application):
        web = Path(settings.BASE_DIR).parent / "AnimateFX/web"
        return LocalHandler(
            application, {"animatefx": web}, "DEV | AFX: LOCAL"
        )
