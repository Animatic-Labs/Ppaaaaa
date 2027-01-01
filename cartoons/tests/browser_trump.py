import uuid

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.test import override_settings
from django.urls import reverse
from playwright.sync_api import sync_playwright

from cartoons import leaves, trump
from cartoons.models import Cartoon
from .browser_smoke import launch


@override_settings(RATE_LIMIT_ENABLED=False)
class TrumpBrowserTests(StaticLiveServerTestCase):
    def test_card_layout_and_purchase(self):
        buyer = User.objects.create_user("browser-buyer")
        cartoon = Cartoon.objects.create(title="Кот", author=buyer)
        other = Cartoon.objects.create(title="Собака")
        leaves.transfer(buyer, 100, "award", "Тест")
        trump.purchase(buyer, cartoon.pk, 10, uuid.uuid4())
        self.client.force_login(buyer)
        with sync_playwright() as pw:
            browser = launch(pw)
            try:
                context = browser.new_context(reduced_motion="reduce")
                page = context.new_page()
                page.goto(self.live_server_url + reverse("index"))
                page.locator("#cookieBannerOk").click()
                self.check_card(page)
                page.locator(".trump-card-link").click()
                self.assertTrue(page.get_by_text(
                    "Войти, чтобы купить место",
                ).is_visible())
                cookie = settings.SESSION_COOKIE_NAME
                context.add_cookies([{
                    "name": cookie,
                    "value": self.client.cookies[cookie].value,
                    "url": self.live_server_url,
                }])
                page.goto(self.live_server_url + reverse(
                    "detail", args=[other.pk],
                ))
                actions = page.locator("#cartoon-actions")
                promote = actions.get_by_text(
                    "Установить на козырное место", exact=True,
                )
                self.assertEqual(promote.count(), 1)
                self.assertFalse(promote.is_visible())
                actions.get_by_role(
                    "button", name="Действия с мультом",
                ).click()
                promote.click()
                self.assertEqual(
                    page.locator("#id_cartoon").input_value(),
                    reverse("detail", args=[other.pk]),
                )
                page.get_by_role("button", name="Перекупить").click()
                page.get_by_text("Козырное место приобретено.").wait_for()
            finally:
                browser.close()
        self.assertEqual(trump.active().cartoon_id, other.pk)
        self.assertEqual(leaves.balance(buyer), 79)

    def check_card(self, page):
        card = page.locator(".cartoon-card.trump-card")
        link = card.locator(".trump-card-link")
        self.assertEqual(link.get_attribute("href"), reverse("trump_place"))
        for width in (1280, 768, 360):
            page.set_viewport_size({"width": width, "height": 900})
            for winter in (True, False):
                page.locator("#winter-style").evaluate(
                    "(el, enabled) => el.disabled = !enabled", winter,
                )
                self.assertEqual(card.evaluate(
                    "el => getComputedStyle(el).outlineColor",
                ), "rgb(214, 165, 43)")
                self.assertEqual(
                    link.evaluate("el => getComputedStyle(el).color"),
                    card.evaluate(
                        "el => getComputedStyle(el).backgroundColor",
                    ),
                )
                box = card.bounding_box()
                stats = card.locator(".card-stats").bounding_box()
                label = link.bounding_box()
                self.assertLessEqual(stats["y"] + stats["height"], label["y"])
                self.assertLessEqual(
                    label["y"] + label["height"], box["y"] + box["height"],
                )
                card.evaluate("""el => {
                    el.classList.remove("trump-card");
                    el.querySelector(".trump-card-link").hidden = true;
                }""")
                ordinary = page.locator(
                    ".cartoon-card",
                ).first.bounding_box()
                self.assertAlmostEqual(box["width"], ordinary["width"],
                                       delta=0.1)
                self.assertAlmostEqual(box["height"], ordinary["height"],
                                       delta=0.1)
                page.locator(".cartoon-card").first.evaluate("""el => {
                    el.classList.add("trump-card");
                    el.querySelector(".trump-card-link").hidden = false;
                }""")
