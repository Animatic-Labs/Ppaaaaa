import base64

from django.contrib.auth.models import User
from django.db import connection
from django.test import RequestFactory, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from cartoons.models import Cartoon, UserPreference
from cartoons.views import cartoon_frame
from cartoons.tests.helpers import PNG_FRAME


class AnimationSourceTests(TestCase):
    def setUp(self):
        self.artist = User.objects.create_user("artist")
        self.item = Cartoon.objects.create(
            author=self.artist, title="Example", frames_data=[PNG_FRAME] * 3,
            frame_backgrounds=["#ffffff", "#000000", "#ffffff"],
        )
        self.endpoint = reverse("cartoon_frame", args=[self.item.pk])
        self.edit = reverse("editor_edit", args=[self.item.pk])
        self.detail = reverse("detail", args=[self.item.pk])
        self.version = self.item.updated_at.isoformat()
        self.params = {"index": 1, "version": self.version}

    def page(self, url, afx=True, px=True, query=None):
        local = {
            "local_afx": afx, "local_px": px, "local_file": lambda _: None,
        }
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url, query, runlocal=local)
        self.assertEqual(response.status_code, 200)
        if url == self.detail or afx:
            self.assertNotContains(response, PNG_FRAME)
            self.assertNotContains(response, "data:image/png;base64,")
            png = [
                q["sql"].upper() for q in queries
                if "cartoons_cartoonframe" in q["sql"].lower()
                and "png" in q["sql"].lower()
            ]
            self.assertTrue(all("SUBSTR" in sql for sql in png), png)
            if (url == self.detail and px) or url == self.edit:
                self.assertEqual(len(png), 1)
        return response

    def test_edit_and_view_metadata(self):
        self.client.force_login(self.artist)
        edit = self.page(self.edit)
        detail = self.page(self.detail)
        config = edit.context["afx_config"]
        self.assertNotIn("frames", config)
        self.assertNotIn("backgrounds", config)
        self.assertEqual(config["revision"], self.version)
        self.assertEqual(config["source"], detail.context["frame_source"])
        self.assertEqual(config["source"], {
            "url": self.endpoint, "version": self.version, "count": 3,
            "width": 1, "height": 1, "fps": self.item.fps,
        })
        for page in (edit, detail):
            self.assertContains(page, "js/animation-source.js", count=1)

    def test_public_continuation_does_not_get_edit_rights(self):
        url = reverse("editor_create")
        page = self.page(url, query={"continue": self.item.pk})
        config = page.context["afx_config"]
        self.assertEqual(config["continuation"], self.item.pk)
        self.assertEqual(config["revision"], "")
        self.assertEqual(config["source"]["version"], self.version)
        self.assertIsNone(self.page(url).context["afx_config"]["source"])
        self.assertEqual(self.client.get(self.edit).status_code, 302)

    def test_pages_use_shared_animation_source(self):
        self.client.force_login(self.artist)
        for afx, px in ((True, False), (False, True)):
            edit = self.page(self.edit, afx, px)
            detail = self.page(self.detail, afx, px)
            self.assertNotContains(edit, PNG_FRAME)
            self.assertNotContains(edit, "data:image/png;base64,")
            self.assertContains(edit, "js/animation-source.js", count=1)
            self.assertContains(detail, "js/animation-source.js", count=1)

    def test_access_revision_and_statistics(self):
        for purpose in ("view", "continue", "edit"):
            params = dict(self.params, purpose=purpose)
            if purpose == "edit":
                for user in (None, User.objects.create_user("other")):
                    if user:
                        self.client.force_login(user)
                    denied = self.client.get(self.endpoint, params)
                    self.assertEqual(denied.status_code, 403)
                self.client.force_login(self.artist)
            frame = self.client.get(self.endpoint, params)
            self.assertEqual(frame.status_code, 200)
            self.assertEqual(frame["X-Frame-Version"], self.version)
            self.assertEqual(frame["X-Frame-Background"], "#000000")
            self.assertIn("no-store", frame["Cache-Control"])
            self.assertEqual(
                frame.content, base64.b64decode(PNG_FRAME.split(",")[1]),
            )
        self.client.logout()
        self.assertEqual(self.client.get(self.endpoint, params).status_code,
                         403)
        self.item.frames_data = [PNG_FRAME]
        self.item.save()
        stale = self.client.get(self.endpoint, self.params)
        self.assertEqual(stale.status_code, 409)
        self.item.refresh_from_db()
        self.assertEqual(self.item.views_count, 0)

    def test_single_query_and_avatar_lock(self):
        params = dict(self.params, purpose="edit")
        request = RequestFactory().get(self.endpoint, params)
        request.user = self.artist
        with self.assertNumQueries(1):
            response = cartoon_frame(request, self.item.pk)
        self.assertEqual(response.status_code, 200)
        UserPreference.objects.update_or_create(
            user=self.artist, defaults={"avatar": self.item},
        )
        self.assertEqual(cartoon_frame(request, self.item.pk).status_code, 403)

    def test_reject_ambiguous_request(self):
        for change in (
            {"index": "1.0"}, {"index": [0, 1]}, {"purpose": "other"},
            {"version": [self.version, self.version]},
        ):
            response = self.client.get(self.endpoint, self.params | change)
            self.assertEqual(response.status_code, 404)
