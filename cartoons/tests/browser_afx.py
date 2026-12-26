"""Opt-in integration test. Run manage.py test cartoons.tests.browser_afx."""
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from wsgiref.simple_server import make_server, WSGIRequestHandler, WSGIServer

from django.conf import settings
from django.contrib.auth.models import User
from django.core.wsgi import get_wsgi_application
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from playwright.sync_api import sync_playwright

from cartoons.management.commands.runlocal import LocalHandler
from scripts.manage_components import check_api
from .browser_smoke import draw_stroke, launch
from cartoons.models import Cartoon, UserPreference


class BrowserServer(WSGIServer):
    # Allow Chromium's parallel connections to queue while Django serves a request.
    request_queue_size = 64


class Quiet(WSGIRequestHandler):
    def log_message(self, *args):
        pass


@override_settings(DEBUG=True, INTERNAL_IPS=[], ALLOWED_HOSTS=["127.0.0.1"], STATIC_URL="/static/")
class AFXBrowser(TransactionTestCase):
    def test_afx(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        self.enterContext(override_settings(MEDIA_ROOT=media.name))
        owner = User.objects.create_user("test-afx")
        UserPreference.objects.update_or_create(user=owner, defaults={"scary_theme_allowed": True})
        self.client.force_login(owner)
        web = Path(settings.BASE_DIR).parent / "AnimateFX/web"
        app = LocalHandler(get_wsgi_application(), {"animatefx": web}, "DEV | AFX: LOCAL")
        with make_server("127.0.0.1", 0, app, server_class=BrowserServer, handler_class=Quiet) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.exercise(f"http://127.0.0.1:{server.server_port}", app)
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(Cartoon.objects.get().title, "Edited")

    def exercise(self, base, app):
        with sync_playwright() as pw:
            browser = launch(pw)
            page = browser.new_context(reduced_motion="reduce").new_page()
            page.set_default_timeout(30000)
            page.context.add_cookies([dict(name=settings.SESSION_COOKIE_NAME,
                value=self.client.cookies[settings.SESSION_COOKIE_NAME].value, url=base)])
            errors = []
            page.on("pageerror", lambda error: errors.append(error.stack))
            page.on("response", lambda r: errors.append((r.url, r.status))
                    if r.request.resource_type == "script" and r.status >= 400 else None)
            new = base + reverse("editor_create")
            roots = app.roots
            app.roots = {}
            page.on("dialog", lambda d: d.accept())
            page.goto(new)
            self.assertEqual(page.locator(".ink-color").get_attribute("data-color"), "#000000")
            page.select_option("#editor-theme", "scary")
            page.wait_for_selector("html[data-site-theme=scary]")
            self.assertEqual(page.locator(".ink-color").get_attribute("data-color"), "#ffffff")
            app.roots = roots

            def opened(tab, url):
                self.assertEqual(tab.goto(url).status, 200)
                tab.wait_for_selector("animate-fx:not([inert]) #save-btn")

            def save(tab, title):
                tab.click("#save-btn")
                tab.fill("#modal-title", title)
                tab.click("#confirm-save")

            def draw():
                box = page.locator("#draw-canvas").bounding_box()
                page.mouse.move(box["x"] + 30, box["y"] + 30)
                page.mouse.down()
                page.mouse.move(box["x"] + 85, box["y"] + 60, steps=5)
                page.mouse.up()

            # Keep the same IndexedDB and session across the pinned -> working upgrade.
            draw_stroke(page)
            previous = page.locator("#draw-canvas").evaluate("c => c.toDataURL()")
            page.wait_for_selector("#draft-status:text-is('Сохранено в браузере')")
            restored = page.context.new_page()
            opened(restored, new)
            restored.locator("#draft-list .btn-primary").first.click()
            restored.wait_for_function("""expected => document.querySelector("animate-fx")
                .shadowRoot.querySelector("#draw-canvas").toDataURL() === expected""", arg=previous)
            restored.close()
            page.bring_to_front()
            opened(page, new)
            self.assertEqual(page.locator("animate-fx").evaluate("el => el.apiVersion"),
                             check_api("AnimateFX", roots["animatefx"]))
            self.assertEqual(page.input_value("#editor-theme"), "scary")
            self.assertEqual(page.locator(".ink-color").get_attribute("data-color"), "#ffffff")
            page.click("#draft-picker form button")
            for theme, ink in [("site", "#000000"), ("scary", "#ffffff")]:
                page.select_option("#editor-theme", theme)
                page.wait_for_selector("#editor-theme:enabled")
                self.assertEqual(page.locator(".ink-color").get_attribute("data-color"), ink)
            draw()
            canvas = page.locator("#draw-canvas")
            before = canvas.evaluate("c => c.toDataURL()")
            page.select_option("#editor-theme", "default")
            page.wait_for_selector("html[data-site-theme=default]")
            self.assertEqual(canvas.evaluate("c => c.toDataURL()"), before)
            save(page, "Created")
            page.wait_for_url("**/cartoon/*/")
            pk = int(page.url.rstrip("/").split("/")[-1])
            edit = base + reverse("editor_edit", args=[pk])
            opened(page, edit)
            self.assertEqual(page.locator(".ink-color").get_attribute("data-color"), "#ffffff")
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
            page.wait_for_url("**/cartoon/*/")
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
            self.assertFalse(guest.locator("#import-file").is_visible())
            self.assertFalse(errors)
            browser.close()
