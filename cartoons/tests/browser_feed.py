"""Opt-in browser test for the feed with the pinned Panetix."""

from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.urls import reverse
from playwright.sync_api import expect, sync_playwright

from cartoons.models import Cartoon, SoundFile
from .browser_smoke import launch
from .helpers import PNG_FRAME


class FeedBrowserTests(StaticLiveServerTestCase):
    def test_mobile_queue_order_and_audio(self):
        author = User.objects.create_user("queue-author")
        items = [
            Cartoon.objects.create(
                title=str(i), author=author, frames_data=[PNG_FRAME] * 2,
            )
            for i in range(5)
        ][::-1]
        # Only the transport is exercised for the upcoming sound files.
        items[1].sound = {"files": 2}
        items[1].save(update_fields=["sound"])
        for index in range(2):
            SoundFile.objects.create(
                cartoon=items[1], position=index, data=b"test",
            )
        urls = [reverse("cartoon_frame", args=[item.pk]) for item in items]
        received = []

        def record(response):
            for index, url in enumerate(urls):
                if url in response.url:
                    received.append((index, "audio=1" in response.url))

        with sync_playwright() as pw, launch(pw) as browser:
            page = browser.new_page(
                viewport={"width": 360, "height": 640},
                is_mobile=browser.browser_type.name == "chromium",
                reduced_motion="reduce",
            )
            page.on("response", record)
            page.goto(self.live_server_url + reverse("feed"))
            page.wait_for_load_state("networkidle")
            self.assertEqual(received, [
                (0, False), (0, False), (1, True), (1, True),
                (1, False), (1, False), (2, False), (2, False),
                (3, False), (3, False),
            ])
        for item in items[1:]:
            item.refresh_from_db()
            self.assertEqual(item.views_count, 0)

    def test_feed_layout_navigation_and_player(self):
        author = User.objects.create_user("feed-browser-author")
        older = Cartoon.objects.create(
            title="Older", author=author, frames_data=[PNG_FRAME] * 2,
        )
        newer = Cartoon.objects.create(
            title="Newer", author=author, frames_data=[PNG_FRAME] * 3,
            description="Description",
        )
        Cartoon.objects.create(title="Anonymous")
        with sync_playwright() as pw, launch(pw) as browser:
            page = browser.new_page(reduced_motion="reduce")
            requests = []
            frame = reverse("cartoon_frame", args=[older.pk])
            page.on("request", lambda r: requests.append(r.url)
                    if frame in r.url else None)
            page.goto(self.live_server_url + reverse("index"))
            if page.locator("#cookieBannerOk").is_visible():
                page.locator("#cookieBannerOk").click()
            page.get_by_role("link", name="Лента", exact=True).click()
            player = page.locator("panetix-player")
            expect(player).to_be_visible()
            expect(player).to_have_js_property("frameCount", 3)
            expect(page.locator("#feed-sort")).to_have_value("new")
            expect(page.get_by_role("heading", name="Newer")).to_be_visible()
            expect(page.locator("#rec-container")).to_have_count(0)
            next_button = page.get_by_role("link", name="Следующий мульт")
            previous = page.get_by_role("button", name="Предыдущий мульт")
            expect(previous).to_be_disabled()
            for width in (1280, 768, 360):
                page.set_viewport_size({"width": width, "height": 640})
                card = page.locator(".feed-layout .card").last
                link = page.get_by_role(
                    "link", name="Перейти на страницу мульта",
                )
                self.assertEqual(
                    link.get_attribute("href"),
                    reverse("detail", args=[newer.pk]),
                )
                for element in (card, link):
                    self.assertAlmostEqual(
                        player.bounding_box()["width"],
                        element.bounding_box()["width"], delta=1,
                    )
                before = next_button.bounding_box()
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                after = next_button.bounding_box()
                self.assertAlmostEqual(before["y"], after["y"], delta=1)
                self.assertLessEqual(
                    after["x"] + after["width"], player.bounding_box()["x"],
                )
            page.wait_for_function("""async () => {
                const db = await new Promise(resolve => {
                    const r = indexedDB.open("feed-media");
                    r.onsuccess = () => resolve(r.result);
                });
                const count = db.transaction("parts")
                    .objectStore("parts").count();
                db.close();
                return new Promise(resolve => {
                    count.onsuccess = () => resolve(count.result === 5);
                });
            }""", timeout=5000)
            self.assertEqual(len(requests), 2)
            next_button.click()
            expect(page.get_by_role("heading", name="Older")).to_be_visible()
            expect(player).to_have_js_property("frameCount", 2)
            page.wait_for_load_state("networkidle")
            self.assertEqual(len(requests), 2)
            page.get_by_role("link", name="Предыдущий мульт").click()
            expect(page.get_by_role("heading", name="Newer")).to_be_visible()
            page.locator("#feed-sort").select_option("popular")
            expect(page.get_by_text("Новых мультов пока нет")).to_be_visible()
        newer.refresh_from_db()
        older.refresh_from_db()
        self.assertEqual(newer.views_count, 2)
        self.assertEqual(older.views_count, 1)

    def test_super_tags(self):
        author = User.objects.create_user("super-author")
        Cartoon.objects.create(
            author=author, title="Лист", frames_data=[PNG_FRAME], tags=["1"],
        )
        with sync_playwright() as pw, launch(pw) as browser:
            page = browser.new_page(viewport={"width": 360, "height": 740})
            page.goto(self.live_server_url + reverse("search"))
            labels = page.locator(".tag-pill-label")
            expect(labels).to_have_text(["Со звуком", "1"])
            labels.last.click()
            expect(page.locator(".cartoon-card")).to_have_count(1)
            page.locator(".navbar-toggler").click()
            expect(page.locator(".search-chip.super-one")).to_be_visible()
            page.locator(".tag-pill-label[data-tag]").click()
            expect(page.locator(".search-chip")).to_have_count(2)
            page.locator(".super-one .search-chip-remove").click()
            expect(page.locator(".search-chip")).to_have_count(1)
            page.goto(self.live_server_url + reverse("feed"))
            page.locator("a.super-one").click()
            expect(page.locator("a.super-one")).to_have_attribute(
                "aria-pressed", "true",
            )
