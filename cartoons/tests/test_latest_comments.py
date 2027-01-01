from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from cartoons.models import Cartoon, Comment
from cartoons.tests.test_contest import ContestTestCase


class LatestTests(TestCase):
    def test_limit_order_reply_and_escaping(self):
        item = Cartoon.objects.create(title="Мульт", preview="test.gif")
        rows = [
            Comment.objects.create(cartoon=item, text=str(i))
            for i in range(11)
        ]
        reply = Comment.objects.create(
            cartoon=item, parent=rows[0], text="<script>test()</script>",
        )
        Comment.objects.create(cartoon=item, is_deleted=True, text="hidden")
        Comment.objects.create(page="wiki:999999", text="unavailable")
        response = self.client.get(reverse("index"))
        self.assertEqual(
            [c["id"] for c in response.context["latest_comments"]],
            [reply.pk] + [c.pk for c in reversed(rows[2:])],
        )
        self.assertContains(response, "&lt;script&gt;test()&lt;/script&gt;")
        url = reverse("detail", args=[item.pk])
        self.assertContains(response, f'href="{url}?comment={reply.pk}"')
        self.assertNotContains(response, "data-like=")


class LatestContestTests(ContestTestCase):
    def test_focus_and_likes(self):
        self.write_contest("one", "One")
        self.write_contest("two", "Two")
        user = User.objects.create(username="reader")
        self.client.force_login(user)
        row = Comment.objects.create(page="one", author=user, text="Hello")
        Comment.objects.create(page="gone", text="Gone")
        self.client.post(reverse("toggle_comment_like", args=[row.pk]))
        response = self.client.get(reverse("index"))
        latest = response.context["latest_comments"]
        self.assertEqual(len(latest), 1)
        self.assertTrue(latest[0]["liked"])
        self.assertContains(
            self.client.get(latest[0]["url"]), f"focusComment: {row.pk},",
        )
        other = reverse("contest", args=["two"])
        self.assertContains(
            self.client.get(other, {"comment": row.pk}), "focusComment: null",
        )
