from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from cartoons.models import Cartoon, Notification, Subscription


class SubscriptionTests(TestCase):
    def setUp(self):
        self.a = User.objects.create_user("artist")
        self.b = User.objects.create_user("reader")
        self.client.force_login(self.b)
        self.url = reverse("subscription", args=[self.a.pk])
        self.profile = reverse("user_profile", args=["artist"])

    def follow(self):
        return self.client.post(self.url, {"action": "subscribe"})

    def test_events(self):
        self.assertContains(self.client.get(self.profile), "Подписаться")
        self.assertRedirects(self.follow(), self.profile)
        self.follow()
        self.assertEqual(Notification.objects.get().owner, self.a)
        work = Cartoon.objects.create(author=self.a, title="Paper")
        work.in_album = False
        work.save()
        work.in_album = True
        work.save()
        detail = reverse("detail", args=[work.pk])
        self.assertContains(self.client.get(detail), "Да, отписаться")
        inbox = reverse("notifications")
        items = self.client.get(inbox).json()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["url"], detail)
        self.assertEqual(items[0]["text"], "Paper")
        self.client.force_login(self.a)
        item = self.client.get(inbox).json()["items"][0]
        self.assertEqual(item["url"], reverse("user_profile", args=["reader"]))

    def test_lists(self):
        self.follow()
        for i in range(20):
            Subscription.objects.create(
                author=self.a, follower=User.objects.create_user(f"u{i}"),
            )
        url = self.profile + "?tab=subscriptions"
        guest = Client()
        self.assertContains(guest.get(url), "Подписчики (21)")
        self.assertContains(guest.get(url + "&page=2"), "reader")
        page = guest.get(reverse("user_profile", args=["reader"]), {
            "tab": "subscriptions", "list": "following",
        })
        self.assertContains(page, self.profile)
        self.assertNotContains(page, "Подписаться")

    def test_permissions(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        data = {"action": "subscribe"}
        own = reverse("subscription", args=[self.b.pk])
        self.assertEqual(self.client.post(own, data).status_code, 400)
        self.assertEqual(Client().post(self.url, data).status_code, 302)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.b)
        self.assertEqual(strict.post(self.url, data).status_code, 403)
        self.assertFalse(Subscription.objects.exists())
        self.follow()
        data = {"action": "unsubscribe"}
        self.assertEqual(self.client.post(self.url, data).status_code, 400)
        self.assertTrue(Subscription.objects.exists())
        data.update(confirm="yes", next="//example.org")
        self.assertRedirects(self.client.post(self.url, data), self.profile)
        self.assertFalse(Subscription.objects.exists())

    def test_block(self):
        self.follow()
        Subscription.objects.create(follower=self.a, author=self.b)
        self.client.force_login(self.a)
        self.client.post(reverse("toggle_block_user", args=["reader"]))
        self.assertFalse(Subscription.objects.exists())
        self.client.force_login(self.b)
        self.assertEqual(self.follow().status_code, 403)
        Cartoon.objects.create(author=self.a, title="Paper")
        self.assertFalse(Notification.objects.filter(owner=self.b).exists())
