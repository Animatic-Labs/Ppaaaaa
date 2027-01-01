"""Run with manage.py test cartoons.tests.browser_drafts and TEST_BROWSER."""

from tempfile import TemporaryDirectory
import base64
import json
import re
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
                "не подтвердил"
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

    def test_publication_errors(self):
        with sync_playwright() as pw, launch(pw) as browser:
            page = browser.new_page()
            url = self.live_server_url + reverse("editor_create")
            page.goto(url)
            self.ready(page)
            draw_stroke(page)
            page.locator("#save-btn").click()
            title = page.locator("#modal-title")
            tags = page.locator("#modal-tags")
            error = page.locator("#save-error")
            publish = page.locator("#confirm-save")
            title.fill("   ")
            tags.fill("x" * 31 + ",a" * 20)
            publish.click()
            expect(title).to_be_focused()
            for control in (title, tags):
                expect(control).to_have_attribute("aria-invalid", "true")
                expect(control).to_have_css(
                    "outline-color", "rgb(255, 100, 100)"
                )
            expect(error).to_contain_text("Введите название мульта")
            expect(error).to_contain_text("20 тегов")
            expect(error).to_contain_text("30 символов")
            title.fill("Тест")
            expect(title).not_to_have_attribute("aria-invalid", "true")
            publish.click()
            expect(tags).to_be_focused()
            tags.fill("тест")
            expect(error).to_be_hidden()
            message = "Неверные данные звука"
            page.route(
                url,
                lambda route: route.fulfill(
                    status=400, json={"error": message}
                ),
            )
            publish.click()
            expect(error).to_have_text(message, timeout=15000)

    def test_publish_again_after_edit_during_finish(self):
        artist = User.objects.create_user("publishing")
        self.client.force_login(artist)
        buf = BytesIO()
        Image.new("RGBA", (3000, 2000)).save(buf, "PNG")
        frame = "data:image/png;base64," + base64.b64encode(
            buf.getvalue()
        ).decode()
        item = Cartoon.objects.create(
            author=artist, title="First", frames_data=[frame] * 5
        )
        initial = item.updated_at.isoformat()
        edit = self.live_server_url + reverse("editor_edit", args=[item.pk])
        detail = self.live_server_url + reverse("detail", args=[item.pk])
        upload = self.live_server_url + reverse("editor_upload")
        with (
            TemporaryDirectory() as root,
            self.settings(MEDIA_ROOT=root),
            sync_playwright() as pw,
            launch(pw) as browser,
        ):
            page = browser.new_page()
            name = settings.SESSION_COOKIE_NAME
            page.context.add_cookies([{
                "name": name, "value": self.client.cookies[name].value,
                "url": self.live_server_url,
            }])
            page.goto(edit)
            self.ready(page)
            afx = page.locator("animate-fx")
            expect(afx).to_have_js_property("projectComplete", True)
            page.locator('.frame-thumb[data-index="2"]').click()
            expect(afx).to_have_js_property("editable", True)
            draw_stroke(page)
            plans, revisions, parts, titles = [], [], [], []

            def collect(request):
                if request.url == upload:
                    if b'name="png"' in request.post_data_buffer:
                        parts.append(1)
                if request.url != edit or request.method != "POST":
                    return
                body = request.post_data_buffer

                def field(key):
                    return re.search(
                        b'name="' + key + b'"\\r\\n\\r\\n([^\\r]+)', body
                    ).group(1).decode()

                titles.append(field(b"title"))
                plans.append(json.loads(field(b"frame_plan")))
                revisions.append(field(b"revision"))

            def delayed(route):
                response = route.fetch()
                afx.evaluate("""el => {
                    const title = el.shadowRoot.getElementById("modal-title");
                    title.value = "Second";
                    title.dispatchEvent(new Event("input"));
                }""")
                route.fulfill(response=response)

            page.on("request", collect)
            page.route(edit, delayed, times=1)
            result = afx.evaluate("el => el.publish()")
            self.assertEqual(titles, ["First"])
            self.assertNotEqual(initial, result["baseRevision"])
            expect(afx).to_have_js_property("dirty", True)
            expect(page.locator("#draft-status")).to_have_text(
                "Сохранено в браузере"
            )
            # Keep multipart data available to Playwright across navigation.
            page.route(edit, lambda route: route.continue_(), times=1)
            page.locator("#save-btn").click()
            page.locator("#confirm-save").click()
            page.wait_for_url(detail, timeout=45000)
            self.assertEqual(plans, [[0, 1, -1, 3, 4], [0, 1, 2, 3, 4]])
            self.assertEqual(parts, [1])
            self.assertEqual(revisions, [initial, result["baseRevision"]])
            self.assertEqual(titles, ["First", "Second"])
            page.goto(edit)
            self.ready(page)
            expect(afx).to_have_js_property("projectComplete", True)

            def lose_confirmation(route):
                self.assertEqual(route.fetch().status, 200)
                route.abort()

            page.route(edit, lose_confirmation, times=1)
            afx.evaluate("""el => {
                const title = el.shadowRoot.getElementById("modal-title");
                title.value = "Third";
                title.dispatchEvent(new Event("input"));
            }""")
            for _ in range(2):
                error = afx.evaluate(
                    "el => el.publish().catch(error => error.code)"
                )
                self.assertEqual(error, "PUBLISH_FAILED")
            expect(afx).to_have_js_property("dirty", True)
            expect(page.locator("#draft-status")).to_have_text(
                "Сохранено в браузере"
            )
            expect(page.locator("#publication-status a")).to_be_visible()
            self.assertEqual(titles, ["First", "Second", "Third"])
        item.refresh_from_db()
        self.assertEqual(item.title, "Third")
        self.assertNotEqual(item.frames_data[2], frame)

    @staticmethod
    def static_handler(application):
        web = Path(settings.BASE_DIR).parent / "AnimateFX/web"
        return LocalHandler(
            application, {"animatefx": web}, "DEV | AFX: LOCAL"
        )
