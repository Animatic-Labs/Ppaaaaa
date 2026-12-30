from io import BytesIO

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, TestCase
from django.urls import reverse
from PIL import Image

from cartoons.mail import mailbox
from cartoons.models import Cartoon, Letter, MailTyping, Mute


class MailTests(TestCase):
    def setUp(self):
        self.a, self.b, self.c = [
            User.objects.create_user(name) for name in "abc"
        ]
        self.admins = [
            User.objects.create_user(name, is_superuser=True)
            for name in ("boss", "chief")
        ]
        self.client.force_login(self.a)

    def url(self, peer):
        return reverse("mail") + "?peer=" + str(peer.pk)

    def post(self, peer, action="send", **data):
        return self.client.post(self.url(peer), {"action": action, **data})

    def count(self):
        return self.client.get(
            reverse("notifications") + "?status"
        ).json()["letters"]

    def test_read_and_ignore(self):
        first = Letter.objects.create(sender=self.b, recipient=self.a)
        Letter.objects.create(sender=self.b, recipient=self.a)
        self.assertEqual(self.count(), 2)
        self.post(self.b, "read", through=first.pk)
        self.assertEqual(self.count(), 1)
        self.post(self.b, "ignore")
        Letter.objects.create(sender=self.b, recipient=self.a, body="hidden!")
        self.assertEqual(self.count(), 0)
        self.assertNotContains(self.client.get(self.url(self.b)), "hidden!")
        self.post(self.b, "restore")
        self.assertEqual(self.count(), 2)
        self.assertContains(self.client.get(self.url(self.b)), "hidden!")
        self.client.force_login(self.c)
        self.assertNotContains(self.client.get(self.url(self.b)), "hidden!")

    def test_contact(self):
        self.client.logout()
        self.client.post(reverse("contact"), {"body": "question"})
        self.assertEqual(Letter.objects.count(), 2)
        self.client.force_login(self.a)
        self.client.post(reverse("mail") + "?peer=support", {
            "action": "send", "body": "help",
        })
        self.assertEqual(Letter.objects.count(), 4)
        url = reverse("mail") + "?peer=guests"
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.admins[0])
        self.assertContains(self.client.get(url), "question")
        self.assertContains(self.client.get(reverse("mail")), "Обращения")

    def test_mute(self):
        Mute.objects.create(user=self.a, reason="spam")
        self.post(self.b, body="no")
        self.post(self.admins[0], body="ok")
        self.assertEqual(Letter.objects.get().body, "ok")

    def test_report_and_attachments(self):
        cartoon = Cartoon.objects.create(author=self.a, title="Example")
        for i in range(11):
            Letter.objects.create(sender=self.a, recipient=self.b, body=str(i))
        raw = BytesIO()
        Image.new("RGB", (10, 10)).save(raw, "PNG")
        self.post(self.b, picture=SimpleUploadedFile("a.png", raw.getvalue()),
                  cartoon=cartoon.pk)
        letter = Letter.objects.latest("pk")
        self.assertEqual(letter.cartoon, cartoon)
        url = reverse("mail_picture", args=[letter.pk])
        self.client.force_login(self.c)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(url)["Content-Type"], "image/webp")
        self.post(self.a, "report")
        for admin in self.admins:
            report = Letter.objects.get(recipient=admin)
            self.assertEqual(report.evidence.count(), 10)
            self.client.force_login(admin)
            self.assertEqual(self.client.get(url).status_code, 200)
            result = self.client.get(reverse("mail") + "?peer=guests")
            self.assertContains(result, "Example")

    def test_bad_image(self):
        self.post(self.b, picture=SimpleUploadedFile("x.png", b"<script>"))
        self.assertFalse(Letter.objects.exists())

    def test_pages(self):
        rows = [
            Letter.objects.create(
                sender=self.b, recipient=self.a, read=i < 35
            )
            for i in range(70)
        ]
        url = self.url(self.b)
        page = self.client.get(url).context
        self.assertEqual(page["first"], rows[35].pk)
        self.assertEqual(page["items"], rows[35:65])
        self.assertTrue(page["newer"])
        older = self.client.get(url + f"&partial&before={rows[35].pk}")
        self.assertEqual(older.context["items"], rows[5:35])
        newer = self.client.get(url + f"&partial&after={rows[64].pk}")
        self.assertEqual(newer.context["items"], rows[65:])
        self.post(self.b, "read", through=rows[-1].pk)
        self.assertEqual(self.client.get(url).context["items"], rows[-30:])

    def test_typing_is_private(self):
        result = self.post(self.b, "typing", active=1)
        self.assertEqual(result.status_code, 204)
        self.client.force_login(self.c)
        url = self.url(self.a) + "&partial&after=0&sidebar=1"
        self.assertEqual(self.client.get(url).context["remaining"], 0)
        self.client.force_login(self.b)
        self.assertGreater(self.client.get(url).context["remaining"], 0)
        self.client.force_login(self.a)
        self.post(self.b, body="sent")
        self.assertFalse(MailTyping.objects.filter(sender=self.a).exists())

    def test_idle_poll_query_budget(self):
        old = Letter.objects.create(sender=self.b, recipient=self.a)
        Letter.objects.create(sender=self.c, recipient=self.a)
        url = self.url(self.b) + f"&partial=1&poll=1&after={old.pk}"
        request = RequestFactory().get(url)
        request.user = self.a
        with self.assertNumQueries(1):
            response = mailbox(request)
        self.assertEqual(response["Content-Type"], "application/json")
        self.post(self.b, "ignore")
        Letter.objects.create(sender=self.b, recipient=self.a)
        state = self.client.get(url).json()
        self.assertFalse(state["compose"])
        self.assertEqual(state["typing"], 0)
