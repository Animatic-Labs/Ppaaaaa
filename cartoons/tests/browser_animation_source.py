"""Shared server source in both mixed runlocal configurations."""
import json
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit
from wsgiref.simple_server import make_server

from django.conf import settings
from django.contrib.auth.models import User
from django.core.wsgi import get_wsgi_application
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from playwright.sync_api import sync_playwright

from cartoons.management.commands.runlocal import LocalHandler
from cartoons.models import Cartoon
from .browser_afx import BrowserServer, Quiet
from .browser_smoke import launch
from .helpers import PNG_FRAME


@override_settings(
    DEBUG=True, INTERNAL_IPS=[], ALLOWED_HOSTS=["127.0.0.1"],
    STATIC_URL="/static/",
)
class SourceBrowser(TransactionTestCase):
    def test_readers(self):
        artist = User.objects.create_user("source-test")
        self.client.force_login(artist)
        item = Cartoon.objects.create(
            author=artist, title="Source", frames_data=[PNG_FRAME] * 2,
            frame_backgrounds=["#000000", "#ffffff"],
        )
        root = Path(settings.BASE_DIR).parent
        app = LocalHandler(get_wsgi_application(), {}, "DEV")
        server = self.enterContext(make_server(
            "127.0.0.1", 0, app, server_class=BrowserServer,
            handler_class=Quiet,
        ))
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        name = settings.SESSION_COOKIE_NAME
        endpoint = base + reverse("cartoon_frame", args=[item.pk])
        edit = base + reverse("editor_edit", args=[item.pk])
        detail = base + reverse("detail", args=[item.pk])
        new = base + reverse("editor_create") + f"?continue={item.pk}"
        with sync_playwright() as pw, launch(pw) as browser:
            context = browser.new_context(reduced_motion="reduce")
            page = context.new_page()
            context.add_cookies([{
                "name": name, "value": self.client.cookies[name].value,
                "url": base,
            }])
            hits = []
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def collect(response):
                if response.url.startswith(endpoint + "?"):
                    params = parse_qs(urlsplit(response.url).query)
                    hits.append((
                        params.get("purpose", ["legacy"])[0],
                        params["index"][0],
                        response.headers.get("x-frame-version"),
                        response.headers.get("x-frame-background"),
                    ))

            version = item.updated_at.isoformat()
            app.roots = {"animatefx": root / "AnimateFX/web"}
            manifest = Path(settings.BASE_DIR) / "components.json"
            pins = json.loads(manifest.read_text("utf-8"))["components"]
            pinned = context.new_page()
            pinned.goto(detail)
            pinned.wait_for_function(
                "document.querySelector('panetix-player')?.currentFrame === 0"
            )
            px = pinned.locator("panetix-player")
            self.assertEqual(
                "v" + px.evaluate("e => e.version"), pins["Panetix"]["tag"]
            )
            pinned.close()
            page.on("response", collect)
            for url, mode in ((edit, "edit"), (new, "continue")):
                hits.clear()
                response = page.goto(url)
                self.assertNotIn(PNG_FRAME, response.text())
                page.wait_for_function(
                    "document.querySelector('animate-fx')?.projectComplete"
                )
                afx = page.locator("animate-fx")
                editable = afx.evaluate("e => e.project.editableOriginal")
                self.assertEqual(editable, mode == "edit")
                self.assertEqual(hits, [
                    (mode, "0", version, "#000000"),
                    (mode, "1", version, "#ffffff"),
                ])
            page.route(
                endpoint + "**", lambda route: route.fulfill(status=409),
                times=1,
            )
            page.goto(edit)
            page.wait_for_function(
                "document.getElementById('afx-loading').textContent"
                ".includes('изменился')"
            )
            failed = page.locator("animate-fx")
            self.assertTrue(failed.evaluate("e => e.inert"))
            self.assertEqual(failed.evaluate("e => e.frameCount"), 0)
            app.roots = {"panetix": root / "Panetix/web"}
            hits.clear()
            page.goto(edit)
            page.wait_for_function(
                "document.querySelector('animate-fx')?.projectComplete"
            )
            afx = page.locator("animate-fx")
            self.assertEqual(
                "v" + afx.evaluate("e => e.version"), pins["AnimateFX"]["tag"]
            )
            self.assertEqual(hits, [
                ("edit", "0", version, "#000000"),
                ("edit", "1", version, "#ffffff"),
            ])
            hits.clear()
            page.goto(detail)
            page.wait_for_function(
                "document.querySelector('panetix-player')?.currentFrame === 0"
            )
            self.assertIn(("view", "0", version, "#000000"), hits)
            app.roots = {"animatefx": root / "AnimateFX/web"}
            page.goto(edit)
            page.wait_for_function(
                "document.querySelector('animate-fx')?.projectComplete"
            )
            page.locator("#advanced-toggle").click()
            page.locator("#layer-add").click()
            page.wait_for_function("""() => {
                const r = document.querySelector("animate-fx").shadowRoot;
                return r.querySelectorAll(".layer-row").length === 2 &&
                    !r.querySelector("#layer-add").closest("[inert]");
            }""")
            page.evaluate("""() => {
                document.querySelector("animate-fx").publish();
            }""")
            page.wait_for_url(detail)
            for url in (edit, new):
                response = page.goto(url)
                self.assertNotIn(PNG_FRAME, response.text())
                page.locator("#advanced-toggle").click()
                page.wait_for_selector(".layer-row:nth-child(2)")
            self.assertFalse(errors, errors)
        item.refresh_from_db()
        self.assertEqual(len(item.layers['stack']), 2)
        self.assertEqual(item.views_count, 3)
