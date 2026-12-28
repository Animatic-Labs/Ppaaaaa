"""Проверка отказа, отмены и повторной публикации с рабочим AFX."""

import wave
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO

from django.conf import settings
from django.urls import reverse
from playwright.sync_api import expect, sync_playwright

from cartoons.leaves import balance, transfer
from cartoons.models import Cartoon, User

from . import browser_afx
from .browser_smoke import draw_stroke, launch


class SoundPaymentBrowser(browser_afx.AFXBrowser):
    def exercise(self, base, app):
        audio = BytesIO()
        with wave.open(audio, "wb") as stream:
            stream.setparams((1, 2, 8000, 0, "NONE", ""))
            stream.writeframes(bytes(16000))
        artist = User.objects.get(username="test-afx")
        db = self.enterContext(ThreadPoolExecutor(max_workers=1))
        with sync_playwright() as pw:
            browser = launch(pw)
            page = browser.new_page()
            name = settings.SESSION_COOKIE_NAME
            page.context.add_cookies([{
                "name": name, "value": self.client.cookies[name].value,
                "url": base,
            }])
            page.set_default_timeout(10000)
            url = base + reverse("editor_create")
            page.goto(url)
            page.wait_for_selector("animate-fx:not([inert]) #save-btn")
            expect(page.locator("#afx-information")).to_contain_text(
                "5000 листиков")
            draw_stroke(page)
            page.set_input_files("#sound-file", {
                "name": "clip.wav", "mimeType": "audio/wav",
                "buffer": audio.getvalue(),
            })
            remove = page.locator("#clip-tools").get_by_text("Удалить")
            expect(remove).to_be_visible()
            page.click("#save-btn")
            page.fill("#modal-title", "Edited")
            error = page.locator("#save-error")
            dialogs = []

            def confirm(dialog):
                dialogs.append(dialog.message)
                if len(dialogs) == 1:
                    dialog.dismiss()
                else:
                    dialog.accept()

            page.on("dialog", confirm)
            page.click("#confirm-save")
            expect(error).to_contain_text("Недостаточно листиков")
            self.assertEqual(dialogs, [])
            db.submit(transfer, artist, 5000, "award", "Приз").result()
            page.click("#confirm-save")
            expect(error).to_contain_text("Публикация отменена")
            self.assertEqual(db.submit(balance, artist).result(), 5000)
            page.click("dialog [data-close].btn-secondary")
            remove.click()
            page.click("#save-btn")
            page.click("#confirm-save")
            page.wait_for_url(lambda target: target != url)
            item = db.submit(Cartoon.objects.get).result()
            edit = base + reverse("editor_edit", args=[item.pk])
            for new_sound in (True, False):
                page.goto(edit)
                page.wait_for_selector("animate-fx:not([inert]) #save-btn")
                if new_sound:
                    page.set_input_files("#sound-file", {
                        "name": "clip.wav", "mimeType": "audio/wav",
                        "buffer": audio.getvalue(),
                    })
                expect(remove).to_be_visible()
                page.click("#save-btn")
                page.click("#confirm-save")
                page.wait_for_url(lambda target: target != edit)
                self.assertEqual(len(dialogs), 2)
                self.assertEqual(db.submit(balance, artist).result(), 0)
            browser.close()
