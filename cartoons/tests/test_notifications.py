from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from cartoons.models import Cartoon, Notification
from cartoons.notifications import notify


class InboxTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("artist")
        self.other = User.objects.create_user("reader")
        self.url = reverse("notifications")

    def test_comment(self):
        item = Cartoon.objects.create(author=self.owner, title="Лес")
        url = reverse("add_comment", args=[item.pk])
        for user in [self.owner, self.other]:
            self.client.force_login(user)
            self.client.post(
                url, {"text": "test"}, content_type="application/json",
            )
        row = Notification.objects.get()
        self.assertEqual(row.actor, self.other)
        self.client.force_login(self.owner)
        data = self.client.get(self.url).json()["items"][0]
        self.assertEqual(data["text"], "test")
        self.assertContains(self.client.get(data["url"]), "focusComment:")
        row.comment.is_deleted = True
        row.comment.save()
        data = self.client.get(self.url).json()["items"][0]
        self.assertEqual(data["text"], "Комментарий удалён")

    def test_private(self):
        notify(self.owner.pk, "mute", message="Спам")
        row = Notification.objects.get()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.other)
        self.assertFalse(self.client.get(self.url).json()["items"])
        for key in [row.pk, "all"]:
            self.client.post(self.url, {"id": key})
        secure = Client(enforce_csrf_checks=True)
        secure.force_login(self.owner)
        response = secure.post(self.url, {"id": "all"})
        self.assertEqual(response.status_code, 403)
        row.refresh_from_db()
        self.assertFalse(row.read)

    def test_limit_and_read(self):
        for i in range(102):
            notify(self.owner.pk, "gift", self.other, message=str(i))
        self.assertEqual(Notification.objects.count(), 100)
        self.client.force_login(self.owner)
        items = self.client.get(self.url).json()["items"]
        self.assertEqual(items[-1]["text"], "2")
        self.client.post(self.url, {"id": items[0]["id"]})
        self.assertEqual(Notification.objects.filter(read=True).count(), 1)
        self.client.post(self.url, {"id": "all"})
        status = self.client.get(self.url + "?status").json()
        self.assertFalse(status["unread"])

    def test_events(self):
        from cartoons.leaves import transfer
        from cartoons.models import Mute

        self.client.force_login(self.other)
        transfer(self.other, 1005, "award", "Приз")
        gift = reverse("leaf_gift")
        page = self.client.post(gift, {
            "recipient": self.owner.username, "amount": 5, "note": "Привет",
        })
        for _ in range(2):
            self.client.post(gift, {"confirm": page.context["confirm"]})
        item = Cartoon.objects.create(author=self.owner, title="Лес")
        url = reverse("give_medal", args=[item.pk])
        self.client.post(url, {"price": 1000})
        self.other.is_staff = True
        self.other.save()
        self.client.post(reverse("mute", args=[self.owner.pk]), {
            "reason": "Спам", "duration": 1, "unit": 1,
        })
        self.assertFalse(Mute.objects.exists())
        self.assertNotIn("_auth_user_id", self.client.session)
        self.client.force_login(self.other)
        self.client.post(reverse("mute", args=[self.owner.pk]), {
            "reason": "Спам", "duration": 1, "unit": 1,
        })
        rows = Notification.objects.filter(owner=self.owner).order_by("id")
        self.assertEqual([r.kind for r in rows], ["gift", "medal", "mute"])
        self.assertEqual(rows[2].until, Mute.objects.get().expires_at)
        self.assertEqual(rows[2].message, "Спам")
