import json
from tempfile import TemporaryDirectory

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from cartoons.models import Cartoon, Notification, Subscription
from cartoons.tests.helpers import PNG_FRAME


class PublishedDraftTests(TestCase):
    def setUp(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        self.enterContext(self.settings(MEDIA_ROOT=media.name))
        self.artist = User.objects.create_user("artist")
        self.reader = User.objects.create_user("reader")
        Subscription.objects.create(author=self.artist, follower=self.reader)
        self.client.force_login(self.artist)
        self.new = reverse("editor_create")
        self.data = {
            "frames": json.dumps([PNG_FRAME]), "fps": "12",
            "title": "RareDraft", "tags": "[]", "is_draft": "1",
        }
        self.client.post(self.new, self.data)
        self.work = Cartoon.objects.get()
        self.assertTrue(self.work.is_draft)
        self.assertFalse(Notification.objects.exists())
        self.detail = reverse("detail", args=[self.work.pk])

    def test_visibility(self):
        self.client.logout()
        page = self.client.get(self.detail)
        self.assertContains(page, "Черновик")
        self.assertNotContains(page, "?continue=")
        self.assertContains(page, 'class="draft-page"')
        self.assertNotContains(page, "rec-container")
        self.assertNotContains(page, "loadRecommendations")
        self.assertNotContains(page, "editor-invite.webp")
        url = reverse("get_recommendations", args=[self.work.pk])
        self.assertEqual(self.client.get(url).json()["html"], "")
        self.assertNotContains(page, 'id="cartoon-like-btn"')
        self.assertNotContains(page, "initComments(")
        self.work.refresh_from_db()
        self.assertGreater(self.work.views_count, 0)
        profile = reverse("user_profile", args=["artist"])
        self.assertContains(self.client.get(profile), "draft-card")
        self.assertFalse(Cartoon.objects.discoverable().exists())
        self.assertNotContains(self.client.get(reverse("index")), "RareDraft")
        search = self.client.get(reverse("search"), {"q": "RareDraft"})
        self.assertNotContains(search, self.detail)
        other = Cartoon.objects.create(author=self.reader, title="Other")
        url = reverse("get_recommendations", args=[other.pk])
        self.assertNotIn("RareDraft", self.client.get(url).json()["html"])
        feed = self.client.get(reverse("feed"), follow=True)
        self.assertNotContains(feed, "RareDraft")
        Cartoon.objects.update(in_album=False)
        self.assertNotContains(self.client.get(profile), "RareDraft")
        self.assertContains(self.client.get(self.detail), "RareDraft")

    def test_access(self):
        pk = self.work.pk
        data = dict(self.data, is_draft="0", continuation_of=pk)
        self.client.logout()
        guest = self.client.post(self.new, self.data)
        self.assertEqual(guest.status_code, 403)
        for user in (None, self.reader, self.artist):
            if user:
                self.client.force_login(user)
                for name in ("toggle_cartoon_like", "toggle_favorite",
                             "add_comment"):
                    url = reverse(name, args=[pk])
                    self.assertEqual(self.client.post(url).status_code, 404)
            editor = self.client.get(self.new, {"continue": pk})
            if user != self.artist:
                self.assertEqual(editor.status_code, 403)
                post = self.client.post(self.new, data)
                self.assertEqual(post.status_code, 403)
        self.assertEqual(editor.status_code, 200)
        self.client.post(self.new, dict(data, title="Next"))
        child = Cartoon.objects.get(continuation_of=self.work)
        self.assertFalse(child.is_draft)
        page = self.client.get(reverse("detail", args=[child.pk]))
        self.assertContains(page, "draft-card")
        self.assertContains(page, "draft-label")
        self.assertContains(page, "rec-container")
        self.assertTrue(Notification.objects.exists())
        child.is_draft = True
        child.save()
        url = reverse("get_continuations", args=[pk])
        self.assertIn("draft-card", self.client.get(url).json()["html"])

    def test_edit(self):
        url = reverse("editor_edit", args=[self.work.pk])
        self.assertContains(self.client.get(url), 'id="publish-draft" checked')
        before = self.work.created_at
        self.client.post(url, dict(self.data, is_draft="0"))
        self.work.refresh_from_db()
        self.assertFalse(self.work.is_draft)
        self.assertGreater(self.work.created_at, before)
        self.client.post(url, self.data)
        self.work.refresh_from_db()
        self.assertTrue(self.work.is_draft)
