from io import BytesIO
from PIL import Image
from tempfile import TemporaryDirectory

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.files.base import ContentFile
from django.test import override_settings
from django.urls import reverse
from playwright.sync_api import expect, sync_playwright

from cartoons.models import Cartoon, Comment
from cartoons.social import build_previews, paths
from .browser_smoke import launch


class SharingBrowser(StaticLiveServerTestCase):
    @classmethod
    def setUpClass(cls):
        media = TemporaryDirectory()
        cls.addClassCleanup(media.cleanup)
        cls.enterClassContext(override_settings(MEDIA_ROOT=media.name))
        super().setUpClass()

    def test_sharing(self):
        user = User.objects.create_user("tester")
        item = Cartoon.objects.create(title="Кот", author=user)
        data = BytesIO()
        Image.new("RGB", (240, 160), "red").save(data, "GIF")
        item.preview.save("cat.gif", ContentFile(data.getvalue()))
        build_previews(item)
        self.client.force_login(user)
        path = reverse("detail", args=[item.pk])
        url = settings.SITE_URL.rstrip("/") + path
        Comment.objects.create(cartoon=item, author=user, text=url)
        with sync_playwright() as pw:
            browser = launch(pw)
            page = browser.new_page()
            page.set_default_timeout(6000)
            key = settings.SESSION_COOKIE_NAME
            page.context.add_cookies([{
                "name": key, "value": self.client.cookies[key].value,
                "url": self.live_server_url,
            }])
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(self.live_server_url + path)
            self.assertEqual(errors, [])
            for element in page.locator('meta[property="og:image"]').all():
                src = element.get_attribute("content")
                self.assertTrue(src.startswith(settings.SITE_URL))
                local = self.live_server_url + src[len(settings.SITE_URL):]
                response = page.request.get(local)
                self.assertEqual(response.status, 200)
                mime = "image/jpeg" if src.endswith(".jpg") else "image/gif"
                self.assertEqual(response.headers["content-type"], mime)
                self.assertLessEqual(len(response.body()), 1000000)
            img = page.locator(".comment-text-clamp img")
            expect(img).to_have_attribute("height", "160")
            self.assertTrue(img.get_attribute("src").endswith(paths(item)[2]))
            page.get_by_text("Вставить мульт", exact=True).first.click()
            page.locator('button img[title="Кот"]').first.click()
            field = page.locator("#comment-text")
            self.assertEqual(field.input_value().strip(), url)
            field = page.locator(".inline-draft").first
            field.fill("Привет " + " ".join([url] * 6))
            expect(field.locator('img[height="48"]')).to_have_count(5)
            field.fill("https://invalid.example" + path)
            expect(field.locator('img[height="48"]')).to_have_count(0)
            page.locator(".reply-btn").first.click()
            reply = page.locator(".reply-form .inline-draft").first
            reply.fill(url)
            expect(reply.locator("img")).to_have_count(1)
            reply.press("Control+a")
            reply.press("Backspace")
            expect(page.locator(".reply-textarea").first).to_have_value("")
            page.locator(".cancel-reply-btn").first.click()
            page.locator(".edit-btn").evaluate("el => el.click()")
            expect(page.locator(".edit-textarea")).to_have_value(url)
            page.locator(".edit-form .inline-draft").first.fill("Кот " + url)
            page.locator(".submit-edit-btn").click()
            expect(img).to_have_attribute("height", "48")
            button = page.locator("#share button.dropdown-toggle")
            status = page.locator("#share small")
            for width in (1280, 360):
                page.set_viewport_size({"width": width, "height": 800})
                button.evaluate(
                    "el => el.scrollIntoView({block:'center',"
                    "behavior:'instant'})"
                )
                position = """el => {
                    const card = el.closest(".card").getBoundingClientRect();
                    const rect = el.getBoundingClientRect();
                    return [rect.x - card.x, rect.y - card.y, card.height];
                }"""
                before = button.evaluate(position)
                button.click()
                page.locator("#copy-link").click()
                expect(status).to_have_text("Ссылка скопирована")
                self.assertEqual(button.evaluate(position), before)
                rect = button.bounding_box()
                box = status.bounding_box()
                self.assertLess(box["y"] + box["height"], rect["y"])
                self.assertAlmostEqual(
                    box["x"] + box["width"] / 2,
                    rect["x"] + rect["width"] / 2,
                    delta=1,
                )
                expect(status).to_be_empty()
            self.assertEqual(errors, [])
            browser.close()
