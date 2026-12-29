"""Opt-in browser test for the feed with the pinned Panetix."""

from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.urls import reverse
from playwright.sync_api import expect, sync_playwright

from cartoons.models import Cartoon
from .browser_smoke import launch
from .helpers import PNG_FRAME


class FeedBrowserTests(StaticLiveServerTestCase):
    def test_feed_layout_navigation_and_player(self):
        author = User.objects.create_user("feed-browser-author")
        older = Cartoon.objects.create(
            title="Older", author=author, frames_data=[PNG_FRAME],
        )
        newer = Cartoon.objects.create(
            title="Newer", author=author, frames_data=[PNG_FRAME],
            description="Description",
        )
        Cartoon.objects.create(title="Anonymous")
        with sync_playwright() as pw, launch(pw) as browser:
            page = browser.new_page(reduced_motion="reduce")
            page.goto(self.live_server_url + reverse("index"))
            if page.locator("#cookieBannerOk").is_visible():
                page.locator("#cookieBannerOk").click()
            page.get_by_role("link", name="Лента", exact=True).click()
            player = page.locator("panetix-player")
            expect(player).to_be_visible()
            expect(player).to_have_js_property("frameCount", 1)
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
            next_button.click()
            expect(page.get_by_role("heading", name="Older")).to_be_visible()
            page.get_by_role("link", name="Предыдущий мульт").click()
            expect(page.get_by_role("heading", name="Newer")).to_be_visible()
            page.locator("#feed-sort").select_option("popular")
            expect(page.get_by_text("Новых мультов пока нет")).to_be_visible()
        newer.refresh_from_db()
        older.refresh_from_db()
        self.assertEqual(newer.views_count, 2)
        self.assertEqual(older.views_count, 1)
