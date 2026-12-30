"""Opt-in integration test. Run manage.py test cartoons.tests.browser_afx."""
import threading
from pathlib import Path
from urllib.parse import urlsplit
from tempfile import TemporaryDirectory
from wsgiref.simple_server import make_server, WSGIRequestHandler, WSGIServer

from django.conf import settings
from django.contrib.auth.models import User
from django.core import mail
from django.core.wsgi import get_wsgi_application
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from playwright.sync_api import TimeoutError, expect, sync_playwright

from cartoons.management.commands.runlocal import LocalHandler
from scripts.manage_components import check_api
from .browser_smoke import draw_stroke, launch
from cartoons.models import Cartoon, UserPreference


class BrowserServer(WSGIServer):
    # Queue Chromium's parallel connections while Django serves a request.
    request_queue_size = 64


class Quiet(WSGIRequestHandler):
    def log_message(self, *args):
        pass


@override_settings(
    DEBUG=True, INTERNAL_IPS=[], ALLOWED_HOSTS=["127.0.0.1"],
    STATIC_URL="/static/",
)
class AFXBrowser(TransactionTestCase):
    def test_guest_registration(self):
        root = Path(settings.BASE_DIR).parent
        app = LocalHandler(
            get_wsgi_application(), {"animatefx": root / "AnimateFX" / "web"},
            "DEV | LOCAL",
        )
        with make_server(
            "127.0.0.1", 0, app, server_class=BrowserServer,
            handler_class=Quiet,
        ) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.exercise_guest(
                    f"http://127.0.0.1:{server.server_port}"
                )
            finally:
                server.shutdown()
                thread.join()

    def exercise_guest(self, base):
        with sync_playwright() as pw, launch(pw) as browser:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.on("dialog", lambda dialog: dialog.dismiss())
            new = base + reverse("editor_create")
            page.goto(new)
            expect(page.locator("#import-file")).to_be_visible()
            page.locator("#import-file").click()
            prompt = page.locator("#afx-registration")
            expect(prompt).to_be_visible()
            expect(prompt).to_contain_text(
                "Для публикации работ на сайте регистрация не нужна"
            )
            prompt.get_by_role("button", name="Отмена").click()
            expect(prompt).not_to_be_visible()
            draw_stroke(page)
            canvas = page.locator("#draw-canvas")
            drawn = canvas.evaluate("c => c.toDataURL()")
            page.locator("#add-frame").click()
            draw_stroke(page)
            page.locator("#save-btn").click()
            # A storage failure must leave the editor and its work intact.
            page.evaluate("""() => {
                window.originalPut = IDBObjectStore.prototype.put;
                IDBObjectStore.prototype.put = function (...args) {
                    if (this.name === "projects")
                        throw new DOMException("Full", "QuotaExceededError");
                    return window.originalPut.apply(this, args);
                };
            }""")
            page.locator("#modal-title").fill("Guest draft")
            expect(page.locator("#confirm-save")).to_be_visible()
            page.locator("#export-file").click()
            expect(prompt).to_be_visible()
            link = prompt.get_by_role("link", name="Зарегистрироваться")
            link.click()
            expect(page.locator("#afx-registration-status")).to_contain_text(
                "Не удалось сохранить черновик"
            )
            self.assertEqual(page.url, new)
            page.evaluate("""() => {
                IDBObjectStore.prototype.put = window.originalPut;
            }""")
            link.click()
            page.wait_for_url("**/register/?**")
            page.locator("#id_username").fill("guestreg")
            page.locator("#id_email").fill("guestreg@example.com")
            page.locator("#id_password1").fill("SuperStrongPass123")
            page.locator("#id_password2").fill("SuperStrongPass123")
            page.locator("#id_agree_to_terms").check()
            page.get_by_role("button", name="Зарегистрироваться").click()
            page.wait_for_url("**/verification-sent/**")
            link = next(
                line.strip() for line in mail.outbox[-1].body.splitlines()
                if "/verify/" in line
            )
            page.goto(base + urlsplit(link).path)
            page.wait_for_url(new)
            editor = page.locator("animate-fx")
            expect(editor).to_have_js_property("frameCount", 2)
            page.locator(".frame-thumb").first.click()
            expect(editor).to_have_js_property("currentFrame", 0)
            page.wait_for_function(
                "(drawn) => document.querySelector('animate-fx').shadowRoot"
                ".getElementById('draw-canvas').toDataURL() === drawn",
                arg=drawn,
            )
            page.locator("#save-btn").click()
            expect(page.locator("#modal-title")).to_have_value("Guest draft")
            with page.expect_download() as download:
                page.locator("#export-file").click()
            self.assertTrue(
                download.value.suggested_filename.endswith(".ppaaaaa")
            )

    def test_afx(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        self.enterContext(override_settings(MEDIA_ROOT=media.name))
        owner = User.objects.create_user("test-afx")
        UserPreference.objects.update_or_create(
            user=owner, defaults={
                "scary_theme_allowed": True, "profile_theme": "scary",
            },
        )
        self.client.force_login(owner)
        root = Path(settings.BASE_DIR).parent
        roots = {n.lower(): root / n / "web"
                 for n in ("AnimateFX", "Panetix")}
        app = LocalHandler(get_wsgi_application(), roots, "DEV | LOCAL")
        with make_server(
            "127.0.0.1", 0, app, server_class=BrowserServer,
            handler_class=Quiet,
        ) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.exercise(f"http://127.0.0.1:{server.server_port}", app)
            finally:
                server.shutdown()
                thread.join()
        cartoon = Cartoon.objects.get()
        self.assertFalse(cartoon.is_draft)
        self.assertEqual(cartoon.title, "Edited")
        self.assertEqual(cartoon.frame_backgrounds, ["#123456"])

    def exercise(self, base, app):
        with sync_playwright() as pw:
            browser = launch(pw)
            page = browser.new_context(reduced_motion="reduce").new_page()
            page.set_default_timeout(30000)
            name = settings.SESSION_COOKIE_NAME
            page.context.add_cookies([{
                "name": name, "value": self.client.cookies[name].value,
                "url": base,
            }])
            errors = []
            page.on("pageerror", lambda error: errors.append(error.stack))

            def record_error(response):
                if (response.request.resource_type == "script"
                        and response.status >= 400):
                    errors.append((response.url, response.status))

            page.on("response", record_error)
            new = base + reverse("editor_create")
            roots = app.roots
            app.roots = {}
            page.on("dialog", lambda d: d.accept())
            page.goto(new)
            self.assertEqual(page.locator("#editor-theme").count(), 0)
            page.wait_for_selector("html[data-site-theme=scary]")
            self.assertEqual(
                page.locator(".ink-color").get_attribute("data-color"),
                "#ffffff",
            )
            expect(page.locator("#draft-option")).to_have_attribute(
                "slot", "publication-options"
            )
            expect(page.locator("#publish-draft")).not_to_be_visible()
            app.roots = roots

            def opened(tab, url):
                self.assertEqual(tab.goto(url).status, 200)
                tab.wait_for_selector("animate-fx:not([inert]) #save-btn")

            def save(tab, title):
                tab.click("#save-btn")
                tab.fill("#modal-title", title)
                draft = tab.locator("#publish-draft")
                expect(draft).to_be_visible()
                row = tab.locator("#draft-option").bounding_box()
                for button in ("#confirm-save", "#saveModal [data-close]"):
                    box = tab.locator(button).last.bounding_box()
                    self.assertLessEqual(row["y"] + row["height"], box["y"])
                if title == "Created":
                    expect(draft).not_to_be_checked()
                    draft.check()
                elif title == "Edited":
                    expect(draft).to_be_checked()
                    draft.uncheck()
                tab.click("#confirm-save")

            def draw():
                box = page.locator("#draw-canvas").bounding_box()
                page.mouse.move(box["x"] + 30, box["y"] + 30)
                page.mouse.down()
                page.mouse.move(box["x"] + 85, box["y"] + 60, steps=5)
                page.mouse.up()

            # Keep IndexedDB and the session across the pinned upgrade.
            draw_stroke(page)
            previous = page.locator("#draw-canvas").evaluate(
                "c => c.toDataURL()",
            )
            page.wait_for_selector(
                "#draft-status:text-is('Сохранено в браузере')",
            )
            restored = page.context.new_page()
            opened(restored, new)
            restored.locator("#draft-list .btn-primary").first.click()
            restored.wait_for_function(
                'expected => document.querySelector("animate-fx")'
                '.shadowRoot.querySelector("#draw-canvas").toDataURL()'
                ' === expected', arg=previous,
            )
            restored.close()
            page.bring_to_front()
            opened(page, new)
            self.assertEqual(
                page.locator("animate-fx").evaluate("el => el.apiVersion"),
                check_api("AnimateFX", roots["animatefx"]),
            )
            self.assertEqual(page.locator("#editor-theme").count(), 0)
            self.assertEqual(
                page.locator(".ink-color").get_attribute("data-color"),
                "#ffffff",
            )
            page.click("#draft-picker form button")
            draw()
            page.click("#bg-toggle")
            page.locator("#bg-color").fill("#123456")
            page.click("#bg-apply")
            save(page, "Created")
            try:
                page.wait_for_url("**/cartoon/*/")
            except TimeoutError as error:
                message = page.locator("#save-error").text_content()
                status = page.locator("#publication-status").text_content()
                self.fail(f"{error}\n{message}\n{status}\n{errors}")
            badge = page.locator("span.badge", has_text="Черновик")
            expect(badge).to_be_visible()
            pk = int(page.url.rstrip("/").split("/")[-1])
            page.wait_for_function(
                'document.querySelector("panetix-player").shadowRoot'
                '.querySelector("#frame-display").style.backgroundColor'
                ' === "rgb(18, 52, 86)"',
            )
            expect(page.locator("body")).to_have_css(
                "background-color", "rgb(48, 50, 53)",
            )
            expect(page.locator("#rec-container")).to_have_count(0)
            action = page.locator(".draft-info a", has_text="Продолжить")
            expect(action).to_be_visible()
            page.goto(base + reverse("user_profile", args=["test-afx"]))
            preview = page.locator(".draft-preview img").bounding_box()
            mark = page.locator(".draft-label").bounding_box()
            for axis, size in (("x", "width"), ("y", "height")):
                gap = (preview[axis] + preview[size]
                       - mark[axis] - mark[size])
                self.assertTrue(0 < gap < 12)
            edit = base + reverse("editor_edit", args=[pk])
            opened(page, edit)
            self.assertEqual(
                page.locator(".ink-color").get_attribute("data-color"),
                "#ffffff",
            )
            stale = page.context.new_page()
            opened(stale, edit)
            page.bring_to_front()
            draw()
            attempts = []

            def flaky(route):
                if b'name="png"' in route.request.post_data_buffer:
                    attempts.append(1)
                    if len(attempts) == 1:
                        return route.abort()
                route.continue_()

            page.route("**/editor/upload/", flaky)
            save(page, "Edited")
            try:
                page.wait_for_url("**/cartoon/*/")
            except TimeoutError as error:
                message = page.locator("#save-error").text_content()
                status = page.locator("#publication-status").text_content()
                self.fail(f"{error}\n{message}\n{status}\n{errors}")
            page.unroute("**/editor/upload/", flaky)
            self.assertEqual(len(attempts), 2)
            with stale.expect_response(edit, timeout=10000) as response:
                save(stale, "Conflict")
            self.assertEqual(response.value.status, 409)
            response.value.finished()
            stale.close()
            page.bring_to_front()
            opened(page, new + "?continue=" + str(pk))
            page.click("#save-btn")
            self.assertFalse(page.locator("#export-file").is_visible())
            guest = browser.new_page()
            opened(guest, new)
            self.assertEqual(guest.locator("#editor-theme").count(), 0)
            self.assertTrue(guest.locator("#import-file").is_visible())
            self.assertFalse(errors)
            browser.close()
