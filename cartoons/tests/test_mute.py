from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from cartoons.models import Cartoon, Comment, Mute
from wiki.models import Page


class MuteTests(TestCase):
    def setUp(self):
        self.staff = User.objects.create(username="mod", is_staff=True)
        self.author = User.objects.create(username="artist")
        self.item = Cartoon.objects.create(
            author=self.author,
            title="HiddenWork",
            preview="test.gif",
        )
        self.url = reverse("mute", args=[self.author.pk])
        self.data = {"reason": "Спам", "duration": 1, "unit": 1}

    def test_permissions_and_validation(self):
        for user in [None, self.author]:
            if user:
                self.client.force_login(user)
            self.assertEqual(
                self.client.post(self.url, self.data).status_code, 403
            )
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(self.url), "Выдать мут")
        self.client.post(self.url, dict(self.data, duration=0))
        self.client.post(self.url, dict(self.data, reason="bad"))
        url = reverse("mute", args=[self.staff.pk])
        self.assertEqual(self.client.post(url, self.data).status_code, 403)
        self.assertFalse(Mute.objects.exists())

    def test_comment_and_expiration(self):
        comment = Comment.objects.create(
            cartoon=self.item,
            author=self.author,
            text="spam",
        )
        reply = Comment.objects.create(
            cartoon=self.item,
            author=self.staff,
            parent=comment,
            text="ok",
        )
        url = reverse("mute_comment", args=[comment.pk])
        self.client.force_login(self.staff)
        listing = reverse("get_comments", args=[self.item.pk])
        comments = self.client.get(listing).json()["comments"]
        self.assertEqual(comments[0]["mute_url"], url)
        profile = reverse("user_profile", args=[self.author.username])
        self.assertContains(self.client.get(profile), self.url)
        self.client.post(url, dict(self.data, duration=-1))
        self.assertTrue(Comment.objects.filter(text="spam").exists())
        self.assertEqual(self.client.post(url, self.data).status_code, 302)
        comment.refresh_from_db()
        self.assertTrue(comment.is_deleted)
        self.assertEqual(comment.text, "")
        reply.refresh_from_db()
        self.client.force_login(self.author)
        url = reverse("add_comment", args=[self.item.pk])
        data = {"text": "test", "parent_id": reply.pk}
        response = self.client.post(url, data, content_type="application/json")
        self.assertEqual(response.status_code, 403)
        Mute.objects.update(expires_at=timezone.now())
        self.assertTrue(Cartoon.objects.visible().exists())
        response = self.client.post(url, data, content_type="application/json")
        self.assertEqual(response.status_code, 201)

    @patch("cartoons.views._contest_file_or_404")
    def test_page_comments(self, contest_file):
        page = Page.objects.create(title="Article")
        self.client.force_login(self.author)
        Mute.objects.create(user=self.author, reason="Флуд")
        for url in [
            reverse("wiki:add", args=[page.pk]),
            reverse("add_page_comment", args=["halloween"]),
        ]:
            response = self.client.post(
                url, {"text": "spam"}, content_type="application/json",
            )
            self.assertEqual(response.status_code, 403)
        self.assertFalse(Comment.objects.exists())

    def test_edit_and_history(self):
        old = Comment.objects.create(
            cartoon=self.item, author=self.author, text="old",
        )
        self.client.force_login(self.author)
        feed = self.client.get(reverse("feed"))
        self.assertEqual(feed.status_code, 302)
        Mute.objects.create(user=self.author, reason="Мат")
        self.assertNotContains(self.client.get(feed.url), self.item.title)
        url = reverse("edit_comment", args=[old.pk])
        response = self.client.post(
            url, {"text": "edited"}, content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        old.refresh_from_db()
        self.assertEqual(old.text, "old")

    def test_visibility_and_removal(self):
        self.client.force_login(self.staff)
        self.client.post(self.url, dict(self.data, unit=0))
        self.assertIsNone(Mute.objects.get().expires_at)
        self.client.logout()
        for name in ("index", "search", "feed"):
            response = self.client.get(reverse(name), {"q": "Hidden"})
            self.assertNotContains(response, self.item.title)
        for name, arg in [
            ("detail", self.item.pk),
            ("user_profile", "artist"),
        ]:
            response = self.client.get(reverse(name, args=[arg]))
            self.assertContains(response, self.item.title)
        other = Cartoon.objects.create(
            author=self.staff,
            title="Other",
            preview="other.gif",
        )
        url = reverse("get_recommendations", args=[other.pk])
        self.assertNotContains(self.client.get(url), self.item.title)
        self.client.force_login(self.staff)
        self.client.post(self.url, {"action": "remove"})
        self.assertContains(self.client.get(reverse("index")), self.item.title)
