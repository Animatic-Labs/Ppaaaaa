from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import AnonymousUser, User
from django.contrib.sessions.models import Session
from django.core import signing
from django.core.management import call_command
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from cartoons import ratelimit
from cartoons.models import Cartoon, CartoonFrame, FrameUpload
from cartoons.tests.helpers import PNG_FRAME
from cartoons.views import (
    GUEST_FEED_COOKIE, GUEST_SEEN_COOKIE, GUEST_SEEN_LIMIT, GUEST_SORT_COOKIE,
    _guest_seen,
)


class PublicRequestHardeningTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("artist", password="x")
        self.item = Cartoon.objects.create(
            author=self.user, title="audit", frames_data=[PNG_FRAME],
        )

    def test_search_has_anon_limit(self):
        url = reverse("search")
        limits = {"search": {"user": [(60, 10)], "anon": [(60, 1)]}}
        with patch.dict(ratelimit.LIMITS, limits, clear=False):
            first = Client().get(url, {"q": "audit", "ajax": "1"})
            second = Client().get(url, {"q": "audit", "ajax": "1"})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 429)
        self.assertIn("error", second.json())

    def test_comment_read_has_anon_limit(self):
        url = reverse("get_comments", args=[self.item.pk])
        limits = {
            "thread_read": {"user": [(60, 10)], "anon": [(60, 1)]},
        }
        with patch.dict(ratelimit.LIMITS, limits, clear=False):
            first = Client().get(url)
            second = Client().get(url)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 429)

    def test_oversized_json_is_rejected_before_parsing(self):
        body = '{"text":"' + ("x" * 40000) + '"}'
        client = Client()
        client.force_login(self.user)
        response = client.post(
            reverse("add_comment", args=[self.item.pk]), body,
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 413)
        self.assertIn("error", response.json())

    def test_anonymous_large_comment_body_not_read(self):
        body = '{"text":"' + ("x" * 40000) + '"}'
        with patch("cartoons.views._json_body") as parse:
            response = Client().post(
                reverse("add_comment", args=[self.item.pk]), body,
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 403)
        parse.assert_not_called()

    def test_deep_json_is_a_bad_request_not_a_server_error(self):
        body = "[" * 12000 + "]" * 12000
        client = Client()
        client.force_login(self.user)
        response = client.post(
            reverse("add_comment", args=[self.item.pk]), body,
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)

    def test_anonymous_detail_uses_cookie_not_database_session(self):
        client = Client()
        before = Session.objects.count()
        response = client.get(reverse("detail", args=[self.item.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Session.objects.count(), before)
        self.assertIn(GUEST_SEEN_COOKIE, response.cookies)

    def test_anonymous_feed_uses_cookie_not_database_session(self):
        client = Client()
        before = Session.objects.count()
        response = client.get(reverse("feed"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Session.objects.count(), before)
        self.assertIn(GUEST_FEED_COOKIE, response.cookies)

    def test_anonymous_comment_sort_is_a_cookie(self):
        client = Client()
        before = Session.objects.count()
        response = client.post(
            reverse("set_comment_sort"), '{"sort":"newest"}',
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Session.objects.count(), before)
        self.assertIn(GUEST_SORT_COOKIE, response.cookies)

    def test_guest_seen_list_is_bounded(self):
        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        request.COOKIES[GUEST_SEEN_COOKIE] = signing.dumps(
            list(range(1, GUEST_SEEN_LIMIT + 50)), salt="guest-seen",
        )
        self.assertEqual(len(_guest_seen(request)), GUEST_SEEN_LIMIT)

    def test_lossless_frame_is_cached_in_database(self):
        url = reverse("cartoon_frame", args=[self.item.pk])
        params = {
            "index": 0, "version": self.item.updated_at.isoformat(),
            "purpose": "view", "lossless": 1,
        }
        with patch(
            "cartoons.ppaaaaa_export.lossless_frame",
            return_value=b"cached-webp",
        ) as lossless:
            first = self.client.get(url, params)
            second = self.client.get(url, params)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.content, b"cached-webp")
        self.assertEqual(first["Content-Type"], "image/webp")
        self.assertEqual(lossless.call_count, 1)
        frame = CartoonFrame.objects.get(cartoon=self.item, position=0)
        self.assertEqual(bytes(frame.webp), b"cached-webp")

    def test_large_declared_upload_body_is_rejected_before_parse(self):
        client = Client()
        client.force_login(self.user)
        oversized = str(34 * 1024 * 1024)
        response = client.post(
            reverse("editor_upload"), {}, CONTENT_LENGTH=oversized,
        )
        self.assertEqual(response.status_code, 413)

    def test_png_size_limit_matches_format(self):
        from cartoons import utils
        self.assertEqual(
            utils.png_error(b"x" * (utils.MAX_FRAME_BYTES + 1)),
            "слишком большой размер",
        )

    def test_cleanup_command_removes_expired_batches(self):
        batch = FrameUpload.objects.create(owner="test")
        FrameUpload.objects.filter(pk=batch.pk).update(
            created_at=timezone.now() - timedelta(hours=2))
        call_command("cleanup_frame_uploads")
        self.assertFalse(FrameUpload.objects.exists())
