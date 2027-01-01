from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from cartoons.models import Cartoon, CartoonLike, Favorite


class AlbumTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_user("artist")
        self.viewer = User.objects.create_user("viewer")
        self.work = Cartoon.objects.create(
            author=self.author, title="RareWork", is_pinned=True,
        )
        self.profile = reverse("user_profile", args=["artist"])
        self.detail = reverse("detail", args=[self.work.pk])
        self.action = reverse("set_album", args=[self.work.pk])
        self.client.force_login(self.author)

    def test_round_trip(self):
        self.assertContains(self.client.get(self.detail), "Убрать из альбома")
        self.assertRedirects(
            self.client.post(self.action, {"in_album": "0"}), self.detail,
        )
        self.assertContains(self.client.get(self.detail), "Вернуть в альбом")
        album = self.client.get(self.profile)
        self.assertNotContains(album, "RareWork")
        self.assertEqual(album.context["total_cartoons"], 1)
        for sort in ("new", "popular", "trending", "trending_24h"):
            page = self.client.get(self.profile, {"tab": "all", "sort": sort})
            self.assertContains(page, "RareWork")
            self.assertContains(page, "Доступен по ссылке")
            self.assertContains(page, 'cartoon-pinned"')
        self.client.post(self.action, {"in_album": "1"})
        self.assertContains(self.client.get(self.profile), "RareWork")
        saved = Cartoon.objects.get(pk=self.work.pk)
        self.assertTrue(saved.is_pinned)
        self.assertEqual(saved.created_at, self.work.created_at)

    def test_card_actions(self):
        self.assertNotContains(self.client.get(self.profile), self.action)
        for value, label in (("0", "Убрать из альбома"),
                             ("1", "Вернуть в альбом")):
            page = self.client.get(self.profile, {"tab": "all"})
            self.assertContains(page, self.action)
            self.assertContains(page, label)
            response = self.client.post(
                self.action, {"in_album": value},
                HTTP_ACCEPT="application/json",
            )
            self.assertEqual(response.json(), {"in_album": value == "1"})
            self.work.refresh_from_db()
            self.assertEqual(self.work.in_album, value == "1")

    def test_access(self):
        self.assertEqual(self.client.get(self.action).status_code, 405)
        self.assertEqual(self.client.post(self.action).status_code, 400)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.author)
        data = {"in_album": "0"}
        self.assertEqual(csrf.post(self.action, data).status_code, 403)
        self.client.logout()
        for user in (None, self.viewer):
            if user:
                self.client.force_login(user)
            self.assertNotContains(self.client.get(self.profile), "?tab=all")
            page = self.client.get(self.profile, {"tab": "all"})
            self.assertEqual(page.status_code, 404)
            self.client.post(self.action, data)
            self.work.refresh_from_db()
            self.assertTrue(self.work.in_album)

    def test_lists_and_history(self):
        self.client.force_login(self.viewer)
        feed = self.client.get(reverse("feed"), follow=True)
        self.assertContains(feed, "RareWork")
        Cartoon.objects.update(in_album=False)
        self.assertNotContains(self.client.get(feed.redirect_chain[0][0]),
                               "RareWork")
        self.assertNotContains(self.client.get(reverse("index")), "RareWork")
        search = self.client.get(reverse("search"), {"q": "RareWork"})
        self.assertNotContains(search, self.detail)
        other = Cartoon.objects.create(author=self.author, title="Other")
        url = reverse("get_recommendations", args=[other.pk])
        self.assertNotIn("RareWork", self.client.get(url).json()["html"])
        CartoonLike.objects.create(cartoon=self.work, user=self.viewer)
        Favorite.objects.create(cartoon=self.work, user=self.viewer)
        profile = reverse("user_profile", args=["viewer"])
        for tab in ("liked", "favorites"):
            page = self.client.get(profile, {"tab": tab})
            self.assertContains(page, "RareWork")
        self.client.logout()
        self.assertContains(self.client.get(self.detail), "RareWork")
