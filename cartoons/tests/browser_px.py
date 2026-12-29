"""Opt-in integration test. Run manage.py test cartoons.tests.browser_px."""

import threading
import wave
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from wsgiref.simple_server import make_server, WSGIRequestHandler, WSGIServer

from django.conf import settings
from django.contrib.auth.models import User
from django.core.wsgi import get_wsgi_application
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from playwright.sync_api import expect, sync_playwright

from cartoons.management.commands.runlocal import LocalHandler
from scripts.manage_components import check_api
from .browser_smoke import launch
from cartoons.models import Cartoon
from cartoons.tests.helpers import PNG_FRAME


class BrowserServer(WSGIServer):
    # Queue parallel Chromium requests.
    request_queue_size = 64


class Quiet(WSGIRequestHandler):
    def log_message(self, *args):
        pass


@override_settings(
    DEBUG=True,
    INTERNAL_IPS=[],
    ALLOWED_HOSTS=["127.0.0.1"],
    STATIC_URL="/static/",
)
class PXBrowser(TransactionTestCase):
    def test_guest_download_registration(self):
        media = self.enterContext(TemporaryDirectory())
        self.enterContext(override_settings(MEDIA_ROOT=media))
        cartoon = Cartoon.objects.create(
            title="Guest download", fps=10, frames_data=[PNG_FRAME],
            frame_backgrounds=["#ffffff"],
        )
        web = Path(settings.BASE_DIR).parent / "Panetix/web"
        app = LocalHandler(get_wsgi_application(), {}, "DEV | LOCAL")
        server = self.enterContext(make_server(
            "127.0.0.1", 0, app, server_class=BrowserServer,
            handler_class=Quiet,
        ))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        url = base + reverse("detail", args=[cartoon.pk])
        register = reverse("register") + f"?download={cartoon.pk}"
        with sync_playwright() as pw, launch(pw) as browser:
            page = browser.new_page()
            for roots in ({}, {"panetix": web}):
                app.roots = roots
                page.goto(url)
                if page.locator("#cookieBannerOk").is_visible():
                    page.locator("#cookieBannerOk").click()
                button = page.locator("#download-cartoon")
                dialog = page.locator("#download-registration")
                expect(dialog).not_to_be_visible()
                button.click()
                expect(dialog).to_be_visible()
                expect(dialog).to_contain_text(
                    "Для публикации работ на сайте регистрация не нужна"
                )
                expect(dialog.get_by_role("link")).to_have_attribute(
                    "href", register
                )
                dialog.get_by_role("button", name="Отмена").click()
                expect(dialog).not_to_be_visible()
                self.assertEqual(page.url, url)
                button.click()
                dialog.get_by_role("link").click()
                page.wait_for_url(base + register)

    def test_px(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        self.enterContext(override_settings(MEDIA_ROOT=media.name))
        owner = User.objects.create_user("test-px")
        cartoon = Cartoon.objects.create(
            title="PX",
            author=owner,
            fps=10,
            frames_data=[PNG_FRAME] * 11,
            frame_backgrounds=["#000000"] + ["#ffffff"] * 10,
        )
        Cartoon.objects.create(
            title="Next",
            author=owner,
            fps=10,
            continuation_of=cartoon,
            frames_data=[PNG_FRAME],
            frame_backgrounds=["#ffffff"],
        )
        audio = BytesIO()
        with wave.open(audio, "wb") as stream:
            stream.setparams((1, 2, 8000, 0, "NONE", ""))
            stream.writeframes(bytes(16000))
        cartoon.sound = {
            "files": 1,
            "mode": "music",
            "clips": [
                {
                    "at": 0,
                    "start": 0,
                    "length": 1,
                    "muted": False,
                    "file": 0,
                    "track": 0,
                    "volume": 1,
                    "fadeIn": 0,
                    "fadeOut": 0,
                }
            ],
        }
        cartoon.save(update_fields=["sound"])
        cartoon.audio_files.create(position=0, data=audio.getvalue())
        self.client.force_login(owner)
        web = Path(settings.BASE_DIR).parent / "Panetix/web"
        app = LocalHandler(
            get_wsgi_application(), {"panetix": web}, "DEV | PX: LOCAL"
        )
        with make_server(
            "127.0.0.1",
            0,
            app,
            server_class=BrowserServer,
            handler_class=Quiet,
        ) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.exercise(
                    f"http://127.0.0.1:{server.server_port}", cartoon, app
                )
            finally:
                server.shutdown()
                thread.join()
        cartoon.refresh_from_db()
        self.assertEqual(cartoon.views_count, 3)

    def exercise(self, base, cartoon, app):
        with sync_playwright() as pw:
            browser = launch(pw)
            page = browser.new_page(reduced_motion="reduce")
            page.set_default_timeout(30000)
            page.context.add_cookies(
                [
                    dict(
                        name=settings.SESSION_COOKIE_NAME,
                        value=self.client.cookies[
                            settings.SESSION_COOKIE_NAME
                        ].value,
                        url=base,
                    )
                ]
            )
            errors, hits = [], []
            page.on("pageerror", lambda error: errors.append(error.stack))
            page.on(
                "response",
                lambda r: (
                    errors.append((r.url, r.status))
                    if r.request.resource_type == "script" and r.status >= 400
                    else None
                ),
            )
            frames = base + reverse("cartoon_frame", args=[cartoon.pk])
            page.on(
                "request",
                lambda r: (
                    hits.append(r.url)
                    if r.url.startswith(frames) and "audio=1" not in r.url
                    else None
                ),
            )
            # Keep the browser context when switching components.
            roots = app.roots
            app.roots = {}
            page.goto(base + reverse("detail", args=[cartoon.pk]))
            page.locator("#frame-display").wait_for(state="visible")
            self.assertEqual(page.locator('a[href="/panetix/"]').count(), 0)
            if page.locator("#cookieBannerOk").is_visible():
                page.locator("#cookieBannerOk").click()
            app.roots = roots
            for endpoint in (
                "get_comments",
                "get_recommendations",
                "get_continuations",
            ):
                url = base + reverse(endpoint, args=[cartoon.pk])
                page.route(url + "?**", lambda route: route.abort(), times=1)
            hits.clear()
            page.goto(base + reverse("detail", args=[cartoon.pk]))
            px = page.locator("panetix-player")
            self.assertEqual(
                px.evaluate("el => el.apiVersion"),
                check_api("Panetix", roots["panetix"]),
            )
            page.wait_for_function(
                "document.querySelector('panetix-player')?.currentFrame === 0"
            )
            self.assertFalse(px.evaluate("p => p.playing"))
            self.assertFalse(px.locator("#volume").is_visible())
            px.locator("#mute").hover()
            self.assertTrue(px.locator("#volume").is_visible())
            volume = px.locator("#volume")
            volume.press("ArrowDown")
            self.assertEqual(volume.input_value(), "0.99")
            px.locator("#mute").click()
            self.assertEqual(volume.input_value(), "0")
            saved = page.evaluate(
                'JSON.parse(localStorage.getItem("panetix.volume.v1"))'
            )
            self.assertEqual(saved, {"level": 0.99, "muted": True})
            px.locator("#mute").click()
            self.assertEqual(volume.input_value(), "0.99")
            for button in (
                "#rec-load-more-btn",
                "#load-more-btn",
                "#continuations-load-more-btn",
            ):
                retry = page.locator(button)
                retry.wait_for(state="visible")
                self.assertIn("Повторить", retry.inner_text())
                retry.click()
                retry.wait_for(state="hidden")
            self.assertIn(
                "Next", page.locator("#continuations-container").inner_text()
            )
            page.wait_for_function(
                """base => performance.getEntriesByType("resource")
                .filter(r => r.name.startsWith(base)
                    && !r.name.includes("audio=1")).length >= 10""",
                arg=frames,
            )
            self.assertEqual(len(hits), 10)
            self.assertTrue(page.locator("#download-cartoon").is_visible())
            self.assertTrue(page.locator(".views-tooltip").first.is_visible())
            self.assertFalse(px.locator("#panetix-file").is_visible())
            px.evaluate("p => p.seek(2)")
            self.assertEqual(px.evaluate("p => p.currentFrame"), 2)
            self.assertEqual(len(hits), 10)
            # Seek with a stale revision.
            page.route(
                frames + "**",
                lambda r: r.continue_(url=frames + "?index=10&version=stale"),
            )
            code = px.evaluate("p => p.seek(10).catch(e => e.code)")
            self.assertEqual(code, "SOURCE_CHANGED")
            self.assertTrue(page.locator("[data-px-fallback]").is_visible())
            page.unroute(frames + "**")
            page.emulate_media(reduced_motion="no-preference")
            page.reload()
            page.wait_for_function(
                """() => {
                    const p = document.querySelector("panetix-player");
                    return p.playing && p.currentFrame > 0;
                }"""
            )
            self.assertEqual(errors, [])
            browser.close()
