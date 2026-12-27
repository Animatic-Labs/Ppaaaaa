"""Opt-in local AFX benchmark. Uses Django's disposable test database."""
import base64
import json
import os
import random
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from wsgiref.simple_server import make_server

from django.conf import settings
from django.contrib.auth.models import User
from django.core.wsgi import get_wsgi_application
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright

from cartoons.management.commands.runlocal import LocalHandler
from cartoons.models import Cartoon
from .browser_afx import BrowserServer, Quiet
from .browser_smoke import launch


def frames(count, detailed):
    rng = random.Random(1110)
    width = 3000 if count <= 15 else 600
    height = width * 2 // 3
    base = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(base)
    if detailed:
        for i in range(1200):
            x = rng.randrange(width)
            y = rng.randrange(height)
            draw.rectangle((x, y, x + width // 30, y + height // 30),
                           fill=(rng.randrange(256), i % 256, 150, 230))
    data = []
    for i in range(count):
        img = base.copy()
        x = width // 8 + (i * 37) % (width * 3 // 4)
        y = height // 3 + (i * 13) % (height // 3)
        r = width // 20
        ImageDraw.Draw(img).ellipse((x-r, y-r, x+r, y+r), fill="red")
        buf = BytesIO()
        img.save(buf, format="PNG")
        data.append("data:image/png;base64," +
                    base64.b64encode(buf.getvalue()).decode())
    return data


@override_settings(
    DEBUG=True, INTERNAL_IPS=[], ALLOWED_HOSTS=["127.0.0.1"],
    STATIC_URL="/static/",
)
class ProfileAFX(TransactionTestCase):
    def test_profile(self):
        mode = os.getenv("AFX_PROFILE", "short")
        root = Path(settings.BASE_DIR).parent
        roots = {"animatefx": root / "AnimateFX/web"}
        app = LocalHandler(get_wsgi_application(), roots, "DEV | AFX: LOCAL")
        media = self.enterContext(TemporaryDirectory())
        self.enterContext(override_settings(MEDIA_ROOT=media))
        server = self.enterContext(make_server(
            "127.0.0.1", 0, app, server_class=BrowserServer,
            handler_class=Quiet,
        ))
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"
        self.script = Path(__file__).with_suffix(".js").read_text("utf-8")
        counts = [0, 1, 15] if mode == "short" else [1, 15, 100, 500, 1000]
        if mode == "slow":
            counts = [15]
        cases = []
        for n in counts:
            for dense in (False, True):
                if mode == "short" and dense:
                    continue
                if mode == "matrix" and not dense and n <= 15:
                    continue
                user = User.objects.create_user(f"test-{n}-{dense}")
                client = self.client_class()
                client.force_login(user)
                name = settings.SESSION_COOKIE_NAME
                token = client.cookies[name].value
                cases.append((n, dense, user, token, frames(n, dense)))
        self.worker = self.enterContext(ThreadPoolExecutor(max_workers=1))
        with sync_playwright() as pw:
            self.browser = launch(pw, "chrome")
            try:
                for i in range(8 if mode == "short" else 3):
                    for case in cases[::1 if i % 2 == 0 else -1]:
                        self.exercise(mode, i, *case)
            finally:
                self.browser.close()

    def exercise(self, mode, run, n, dense, user, token, data):
        path = reverse("editor_create")
        if n:
            item = self.worker.submit(
                Cartoon.objects.create,
                author=user, title="Profile", frames_data=data,
                fps=10, frame_backgrounds=["#ffffff"] * n,
            ).result()
            path = reverse("editor_edit", args=[item.pk])
        ctx = self.browser.new_context(viewport={"width": 1280, "height": 900})
        ctx.add_cookies([{
            "name": settings.SESSION_COOKIE_NAME, "value": token,
            "url": self.url,
        }])
        ctx.add_init_script(
            "window.longRun=" + json.dumps(n > 15) + ";\n" + self.script
        )
        for warm in (False, True):
            page = ctx.new_page()
            page.on("dialog", lambda dialog: dialog.accept())
            page.on("pageerror", lambda error: print(error, flush=True))
            dev = ctx.new_cdp_session(page)
            if warm:
                dev.send("Storage.clearDataForOrigin", {
                    "origin": self.url, "storageTypes": "indexeddb",
                })
            if mode == "slow":
                dev.send("Network.enable")
                dev.send("Network.emulateNetworkConditions", {
                    "offline": False, "latency": 100,
                    "downloadThroughput": 512000, "uploadThroughput": 256000,
                })
            page.goto(self.url + path, wait_until="domcontentloaded")
            self.assertEqual(page.url, self.url + path)
            m = page.evaluate("window.measureAfx")
            m.update(run=run, warm=warm, count=n, dense=dense, mode=mode)
            dev.send("HeapProfiler.collectGarbage")
            m["heap"] = dev.send("Runtime.getHeapUsage")["usedSize"]
            if warm and (mode != "short" or 1 <= run <= 3):
                m["publish"] = page.evaluate("publishAfx()")
            m["released"] = page.evaluate("releaseAfx()")
            page.goto("about:blank")
            dev.send("HeapProfiler.collectGarbage")
            m["after"] = dev.send("Runtime.getHeapUsage")["usedSize"]
            print("AFX", json.dumps(m), flush=True)
            page.close()
        ctx.close()
        if n:
            self.worker.submit(item.delete).result()
