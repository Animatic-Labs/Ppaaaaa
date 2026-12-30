"""Opt-in real-browser smoke test of both standalone components.

Run in a local development environment with Playwright installed:
    python cartoons/tests/browser_smoke.py
No production site, account, or network access is used by the test.
"""

import argparse
import functools
import os
import json
import tempfile
import threading
import zipfile
from contextlib import contextmanager, nullcontext
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[2]


def launch(pw, channel=None):
    channel = channel or os.environ.get("TEST_BROWSER", "chrome")
    if channel == "firefox":
        browser = pw.firefox.launch()
    elif channel in ("chrome", "msedge"):
        browser = pw.chromium.launch(
            channel=channel,
            args=[
                "--host-resolver-rules=MAP * ~NOTFOUND,"
                " EXCLUDE 127.0.0.1, EXCLUDE localhost"
            ],
        )
    else:
        raise ValueError(channel)
    print(channel, browser.version, flush=True)
    return browser


def component(name, working, offline):
    web = (ROOT.parent if working else ROOT / "components") / name / "web"
    print(web, flush=True)
    return (
        nullcontext((web / "index.html").as_uri()) if offline else serve(web)
    )


@contextmanager
def serve(folder):
    assert (folder / "index.html").is_file(), folder
    handler = functools.partial(SimpleHTTPRequestHandler, directory=folder)
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/index.html"
        finally:
            server.shutdown()
            thread.join()


def check_archive(path, modern, working):
    with zipfile.ZipFile(path) as archive:
        assert archive.testzip() is None
        meta = json.loads(archive.read("metadata.json"))
        version = "1.3" if working else "1.2" if modern else "1.0"
        assert meta["format_version"] == version
        assert meta["title"] == "Browser smoke"
        assert meta["fps"] == 10
        assert meta["frame_count"] == 2
        assert meta["frame_backgrounds"] == ["#000000", "#ffffff"]
        assert meta["tags"] == ["smoke", "test"]
        assert meta["description"] == "Local browser test"
        names = archive.namelist()
        assert names[0] == "metadata.json"
        assert len(names) == 3, names
        for index, name in enumerate(names[1:], start=1):
            assert name in (
                f"frames/{index:06d}.png",
                f"frames/{index:06d}.webp",
            ), name
            raw = archive.read(name)
            if name.endswith(".png"):
                assert raw.startswith(b"\x89PNG\r\n\x1a\n"), name
            else:
                assert raw[:4] == b"RIFF" and raw[8:12] == b"WEBP", name


def draw_stroke(page):
    canvas = page.locator("#draw-canvas")
    canvas.scroll_into_view_if_needed()
    box = canvas.bounding_box()
    assert box, "Canvas is not visible"
    x, y = box["x"] + box["width"] * 0.3, box["y"] + box["height"] * 0.4
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + box["width"] * 0.3, y + box["height"] * 0.15, steps=8)
    page.mouse.up()
    # Read the rendered drawing layer, not merely the frame list.
    assert canvas.evaluate(
        """c => c.getContext('2d').getImageData(0,0,c.width,c.height)
              .data.some((v,i)=>i%4===3 && v!==0)"""
    ), "Drawing produced no visible pixels"


def expect_frames(page, count, current=None):
    component = page.locator("animate-fx")
    if component.count():
        expect(component).to_have_js_property("frameCount", count)
        if current is not None:
            expect(component).to_have_js_property("currentFrame", current)
    else:
        # Legacy releases render the whole strip and have no public API.
        expect(page.locator(".frame-thumb")).to_have_count(count)


def run_smoke(channel, working=False, offline=False):
    with (
        component("AnimateFX", working, offline) as editor_url,
        component("Panetix", working, offline) as player_url,
        tempfile.TemporaryDirectory() as work,
        sync_playwright() as pw,
        launch(pw, channel) as browser,
    ):
        ctx = browser.new_context(
            accept_downloads=True, viewport={"width": 1280, "height": 900}
        )
        ctx.set_offline(offline)
        errors, uploads, dialogs = [], [], []
        ctx.on(
            "request",
            lambda r: uploads.append(r.url)
            if r.url.startswith(("http:", "https:"))
            and (offline or not r.url.startswith("http://127.0.0.1:"))
            else None,
        )
        decision = {"accept": False}
        editor = ctx.new_page()
        editor.on("pageerror", lambda error: errors.append(str(error)))
        editor.on(
            "request",
            lambda request: uploads.append(request.url)
            if request.method != "GET"
            else None,
        )

        def editor_dialog(dialog):
            dialogs.append((dialog.type, dialog.message))
            if dialog.type == "confirm" and decision["accept"]:
                dialog.accept()
            else:
                dialog.dismiss()

        editor.on("dialog", editor_dialog)
        editor.goto(editor_url)
        expect_frames(editor, 1)
        expect(editor.locator(".editor-left")).not_to_have_attribute(
            "inert", ""
        )
        modern = bool(editor.locator("animate-fx").count())
        if working:
            assert modern
        if modern:
            expect(editor.locator("animate-fx")).to_have_js_property(
                "apiVersion",
                "1.12" if working else "1.11",
            )
            editor.locator("#bg-toggle").click()
            if working:
                editor.locator("#bg-palette [data-color='#000000']").click()
                editor.locator("#bg-apply").click()
        draw_stroke(editor)
        editor.locator("#add-frame").click()
        expect_frames(editor, 2)
        editor.locator("#bg-toggle").click()
        if working:
            editor.locator("#bg-palette [data-color='#ffffff']").click()
            editor.locator("#bg-apply").click()
        draw_stroke(editor)
        files = []
        extensions = [".ppaaaaa", ".2p5a"]
        if modern:
            extensions = [".ppaaaaa", ".gif"]
            if working:
                extensions.append(".webm")
        if modern:
            toggle = editor.locator("#advanced-toggle")
            if toggle.count():
                toggle.click()
            editor.locator("#modal-fps").fill("10")
        for ext in extensions:
            editor.locator("#save-btn").click()
            expect(editor.locator("#saveModal")).to_be_visible()
            editor.locator("#modal-title").fill("Browser smoke")
            if not modern:
                editor.locator("#modal-fps").fill("10")
            editor.locator("#modal-tags").fill("smoke, test")
            editor.locator("#modal-description").fill("Local browser test")
            if not files:
                expect(editor.locator("#file-extension")).to_have_value(
                    ".ppaaaaa"
                )
            editor.locator("#file-extension").select_option(ext)
            with editor.expect_download(timeout=60_000) as download_info:
                editor.locator("#export-file").click()
            download = download_info.value
            assert download.suggested_filename == "Browser smoke" + ext, (
                download.suggested_filename
            )
            target = Path(work) / download.suggested_filename
            download.save_as(target)
            if ext == ".gif":
                from PIL import Image
                with Image.open(target) as gif:
                    assert gif.format == "GIF" and gif.n_frames == 2
                    gif.load()
                    gif.seek(1)
                    gif.load()
            elif ext == ".webm":
                assert target.read_bytes()[:4] == b"\x1a\x45\xdf\xa3"
            else:
                check_archive(target, modern, working)
            files.append(target)
            expect(editor.locator("#saveModal")).to_be_hidden()
        print("PASS: real canvas drawing and download extensions", flush=True)

        expect(editor.locator("#draft-status")).to_have_text(
            "Сохранено в браузере"
        )
        restored = ctx.new_page()
        restored.goto(editor_url)
        restored.locator("#draft-list .btn-primary").click(timeout=5000)
        expect_frames(restored, 2)
        expect(restored.locator("#modal-title")).to_have_value("Browser smoke")
        restored.close()
        print("PASS: standalone draft recovery", flush=True)

        editor.locator("#delete-frame").click()
        expect_frames(editor, 1)
        decision["accept"] = False
        with editor.expect_event("dialog") as canceled:
            editor.locator("#cartoon-file").set_input_files(files[0])
        assert canceled.value.type == "confirm"
        expect_frames(editor, 1)
        decision["accept"] = True
        for file in files:
            editor.locator("#cartoon-file").set_input_files(file)
            expect(editor.locator("#file-status")).to_have_text(
                "Мульт открыт" if modern else "Файл открыт", timeout=60_000
            )
            expect_frames(editor, 2)
        damaged = Path(work) / "bad.2p5a"
        damaged.write_bytes(b"not a zip")
        editor.locator("#cartoon-file").set_input_files(damaged)
        expect(editor.locator("#file-status")).to_contain_text("Ошибка")
        expect_frames(editor, 2)
        print(
            "PASS: real file picker, confirmation and damaged-file recovery",
            flush=True,
        )

        player = ctx.new_page()
        player.on("pageerror", lambda error: errors.append(str(error)))
        player.on(
            "request",
            lambda request: uploads.append(request.url)
            if request.method != "GET"
            else None,
        )
        player.goto(player_url)
        if modern:
            expect(player.locator("panetix-player")).to_have_js_property(
                "apiVersion", "1.5" if working else "1.3"
            )
        expect(player.locator("#play-pause-btn")).to_be_disabled()
        for file in files:
            player.locator("#panetix-file").set_input_files(file)
            expect(player.locator("#panetix-title")).to_have_text(
                "Browser smoke", timeout=60_000
            )
            expect(player.locator("#panetix-file")).to_be_enabled()
            expect(player.locator("#panetix-status")).to_contain_text(
                "2 кадров"
            )
            expect(player.locator("#frame-display")).to_be_visible()
            expect(player.locator("#play-pause-btn")).to_contain_text("Пауза")
            player.locator("#play-pause-btn").click()
            expect(player.locator("#play-pause-btn")).to_contain_text(
                "Воспроизвести"
            )
            player.locator("#frame-slider").press("Home")
            expect(player.locator("#frame-counter")).to_have_text("1 / 2")
            expect(player.locator("#frame-display")).to_have_css(
                "background-color",
                "rgb(255, 255, 255)" if file.suffix in (".gif", ".webm")
                else "rgb(0, 0, 0)"
            )
            player.locator("#frame-slider").press("End")
            expect(player.locator("#frame-counter")).to_have_text("2 / 2")
            expect(player.locator("#frame-display")).to_have_css(
                "background-color", "rgb(255, 255, 255)"
            )
        player.locator("#panetix-file").set_input_files(damaged)
        expect(player.locator("#panetix-status")).to_contain_text(
            "Не удалось"
            if player.locator("panetix-player").count()
            else "Ошибка"
        )
        if player.locator("panetix-player").count():
            expect(player.locator("#frame-display")).to_be_hidden()
            player.locator("#panetix-file").set_input_files(files[0])
        expect(player.locator("#frame-display")).to_be_visible()
        assert not errors, errors
        assert not uploads, uploads
        ctx.close()
        print(
            "PASS: playback, pause, slider, backgrounds, errors"
            " and no uploads",
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--channel",
        default="msedge",
        help="Browser channel, e.g. msedge or chrome",
    )
    parser.add_argument(
        "--working", action="store_true", help="standalone sibling sources"
    )
    parser.add_argument(
        "--offline", action="store_true", help="file:// without network"
    )
    run_smoke(**vars(parser.parse_args()))
