"""Embedded component layout on a disposable Django site."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from wsgiref.simple_server import make_server

from django.conf import settings
from django.contrib.auth.models import User
from django.core.wsgi import get_wsgi_application
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from playwright.sync_api import expect, sync_playwright

from cartoons.management.commands.runlocal import LocalHandler
from cartoons.models import Cartoon, UserPreference
from .browser_afx import BrowserServer, Quiet
from .browser_smoke import launch
from .helpers import PNG_FRAME


@override_settings(
    DEBUG=True, INTERNAL_IPS=[], ALLOWED_HOSTS=["127.0.0.1"],
    STATIC_URL="/static/",
)
class EmbeddedLayout(TransactionTestCase):
    def test_components(self):
        media = self.enterContext(TemporaryDirectory())
        self.enterContext(override_settings(MEDIA_ROOT=media))
        owner = User.objects.create_user("layout")
        UserPreference.objects.update_or_create(
            user=owner, defaults={"scary_theme_allowed": True},
        )
        item = Cartoon.objects.create(
            title="Layout", author=owner, fps=10, frames_data=[PNG_FRAME],
            frame_backgrounds=["#ffffff"],
        )
        self.client.force_login(owner)
        root = Path(settings.BASE_DIR).parent
        roots = {n.lower(): root / n / "web" for n in ("AnimateFX", "Panetix")}
        app = LocalHandler(get_wsgi_application(), roots, "DEV | LOCAL")
        server = self.enterContext(make_server(
            "127.0.0.1", 0, app, server_class=BrowserServer,
            handler_class=Quiet,
        ))
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"
        with sync_playwright() as pw:
            browser = launch(pw)
            page = browser.new_page(reduced_motion="reduce")
            name = settings.SESSION_COOKIE_NAME
            page.context.add_cookies([{
                "name": name, "value": self.client.cookies[name].value,
                "url": base,
            }])
            page.goto(base + reverse("editor_create"))
            afx = page.locator("animate-fx")
            expect(afx).to_have_js_property("editable", True)
            expect(afx.locator("header")).to_be_hidden()
            expect(page.locator("#editor-theme")).to_have_count(0)
            page.keyboard.press("e")
            expect(afx.locator("#eraser-tool.active")).to_be_visible()
            page.keyboard.press("b")
            expect(afx.locator("#pencil-tool.active")).to_be_visible()
            page.keyboard.press("Equal")
            size = afx.locator(".size-btn.active")
            # Equal changes 20 to 24, between the preset buttons.
            expect(size).to_have_count(0)
            self.assertTrue(page.evaluate("""() =>
                !document.body.dispatchEvent(new KeyboardEvent("keydown", {
                    code:"Minus", bubbles:true, cancelable:true
                }))
            """))
            page.keyboard.press("c")
            afx.evaluate("el => el.addFrame()")
            expect(afx).to_have_js_property("currentFrame", 1)
            expect(afx).to_have_js_property("editable", True)
            page.keyboard.press("v")
            expect(afx).to_have_js_property("frameCount", 2)
            page.keyboard.press("Home")
            expect(afx).to_have_js_property("currentFrame", 0)
            expect(afx).to_have_js_property("editable", True)
            page.keyboard.press("Shift+ArrowRight")
            expect(afx).to_have_js_property("currentFrame", 1)
            expect(afx).to_have_js_property("editable", True)
            page.keyboard.press("z")
            expect(afx).to_have_js_property("currentFrame", 0)
            expect(afx).to_have_js_property("editable", True)
            page.keyboard.press("f")
            page.wait_for_function("document.fullscreenElement === "
                                   "document.querySelector('animate-fx')")
            page.locator("#afx-fullscreen").click()
            page.wait_for_function("!document.fullscreenElement")
            panel = afx.locator(".info-panel")
            color = "el => getComputedStyle(el).backgroundColor"
            before = panel.evaluate(color)
            csrf = page.locator("#afx-mount [name=csrfmiddlewaretoken]")
            response = page.request.post(
                base + reverse("update_appearance"),
                form={"theme": "scary", "badge": "none",
                      "csrfmiddlewaretoken": csrf.input_value()},
                headers={"Referer": page.url},
            )
            self.assertTrue(response.ok)
            page.reload()
            page.wait_for_selector("html[data-site-theme=scary]")
            self.assertNotEqual(before, panel.evaluate(color))
            page.goto(base + reverse("detail", args=[item.pk]))
            px = page.locator("panetix-player")
            expect(px.locator("#frame-display")).to_be_visible()
            expect(px.locator("h1")).to_be_hidden()
            expect(px.locator("#panetix-status")).to_be_hidden()
            expect(px.locator("#px-version")).to_be_visible()
            expect(px).to_contain_text("Другие зрители не видят эту кнопку")
            button = px.locator("#px-fullscreen")
            for width in (1280, 360):
                page.set_viewport_size({"width": width, "height": 800})
                views = px.locator(".views-tooltip").bounding_box()
                box = button.bounding_box()
                self.assertGreater(box["x"], views["x"])
                self.assertLessEqual(box["x"] + box["width"], width)
            button.click()
            expect(button).to_have_attribute("aria-pressed", "true")
            button.click()
            page.wait_for_function("!document.fullscreenElement")
            browser.close()
