from datetime import timedelta

from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from cartoons import leaves
from cartoons.models import Cartoon, Medal, Studio, UserBlock
from cartoons.studios import preset, tick


@override_settings(RATE_LIMIT_ENABLED=False)
class Studios(TestCase):
    def setUp(self):
        self.a = User.objects.create_user("artist")
        self.b = User.objects.create_user("friend")
        self.client.force_login(self.a)
        leaves.transfer(self.a, 12000, "award", "Приз")
        self.index = reverse("studios")
        self.client.post(self.index, dict(
            op="create", name="Коты", mode="owner",
        ))
        self.s = Studio.objects.get()
        self.url = reverse("studio", args=[self.s.pk])

    def post(self, op, **args):
        return self.client.post(self.url, dict(op=op, **args))

    def test_purchase(self):
        self.assertEqual(leaves.balance(self.a), 2000)
        self.assertContains(self.client.get(self.index), "Коты")
        self.assertContains(self.client.get(self.url), "Бюджет")
        self.client.post(self.index, dict(
            op="create", name="Псы", mode="vote",
        ))
        self.assertEqual(Studio.objects.count(), 1)

    def test_no_cashout(self):
        c = Cartoon.objects.create(author=self.b, title="Пёс")
        self.post("donate", amount=1000)
        self.post("medal", id=c.pk)
        medal = Medal.objects.get()
        self.assertEqual(medal.studio, self.s)
        self.assertEqual(self.s.balance(), 0)
        self.assertEqual(leaves.balance(self.a), 1000)
        self.client.force_login(self.b)
        url = reverse("redeem_medal", args=[c.pk, medal.pk])
        html = render_to_string("cartoons/_medals.html", {
            "user": self.b, "medals": [medal], "cartoon": c,
        })
        self.assertNotIn(url, html)
        self.assertIn("без обмена", html)
        self.post("join")
        self.s.closing = timezone.now()
        self.s.save()
        self.assertEqual(self.client.post(url).status_code, 404)
        self.assertEqual(leaves.balance(self.b), 0)
        self.assertTrue(Medal.objects.exists())

    def test_chat_and_permissions(self):
        self.post("chat", text="секрет")
        self.post("invite", username="friend")
        self.client.force_login(self.b)
        self.assertNotContains(self.client.get(self.s.profile_url), "секрет")
        self.post("join")
        room = reverse("mail") + f"?room={self.s.pk}"
        self.assertContains(self.client.get(room), "секрет")
        self.assertEqual(self.post("close").status_code, 403)
        self.post("leave")
        self.assertNotContains(self.client.get(self.s.profile_url), "секрет")

    def test_joint(self):
        self.post("release", confirm="yes")
        self.post("rules", **preset("joint"))
        self.post("invite", username="friend")
        p = self.s.studiopost_set.get(kind="poll")
        self.post("vote", id=p.pk, choice="yes")
        self.assertTrue(self.s.seat_set.filter(state="invite").exists())
        self.assertEqual(self.post("release").status_code, 403)

    def test_rotation(self):
        self.s.rules = preset("rotate")
        self.s.protected = False
        self.s.since -= timedelta(days=31)
        self.s.save()
        self.s.seat_set.create(user=self.b, candidate=True)
        tick(self.s)
        self.assertEqual(self.s.director, self.b)

    def test_comment(self):
        c = Cartoon.objects.create(author=self.b, title="Пёс")
        url = reverse("add_comment", args=[c.pk])
        self.client.post(reverse("studio_switch"), {"studio": self.s.pk})
        data = dict(text="Привет")
        self.client.post(url, data, content_type="application/json")
        self.assertIn("Коты", c.comments.get().display_author())
        UserBlock.objects.create(blocker=self.b, blocked=self.a)
        r = self.client.post(url, data, content_type="application/json")
        self.assertEqual(r.status_code, 403)

    def test_publish_and_confirm(self):
        from tempfile import TemporaryDirectory
        from .test_background_save import form, XHR

        self.s.seat_set.create(user=self.b)
        self.client.force_login(self.b)
        self.post("follow")
        self.client.force_login(self.a)
        with TemporaryDirectory() as root, self.settings(MEDIA_ROOT=root):
            self.client.post(reverse("studio_switch"), {"studio": self.s.pk})
            response = self.client.post(
                reverse("editor_create"), form(), **XHR,
            )
            self.assertEqual(response.status_code, 200)
            c = Cartoon.objects.get(studio=self.s)
            self.assertTrue(self.b.notification_set.filter(
                cartoon=c, kind="publish",
            ).exists())
            self.post("author", username="friend", cartoon=c.pk,
                      craft="Сценарий")
            credit = c.credit_set.get()
            self.assertFalse(credit.confirmed)
            self.client.force_login(self.b)
            self.client.post(self.index, dict(
                op="credit", id=credit.pk, yes="yes",
            ))
            self.post("leave")
            credit.refresh_from_db()
            self.assertTrue(credit.confirmed)
            self.assertContains(self.client.get(reverse(
                "detail", args=[c.pk],
            )), "Сценарий")

    def test_promote_and_limit(self):
        c = Cartoon.objects.create(author=self.a, studio=self.s)
        self.post("donate", amount=1000)
        self.post("promote", id=c.pk, amount=10)
        self.assertEqual(self.s.balance(), 990)
        self.assertEqual(leaves.balance(self.a), 1000)
        self.s.rules["limit"] = 10
        self.s.save()
        self.post("promote", id=c.pk, amount=100)
        self.assertEqual(self.s.balance(), 990)

    def test_block_studio(self):
        c = Cartoon.objects.create(author=self.b, title="Пёс")
        self.client.force_login(self.b)
        self.post("block")
        self.client.force_login(self.a)
        self.client.post(reverse("studio_switch"), {"studio": self.s.pk})
        response = self.client.post(
            reverse("add_comment", args=[c.pk]),
            dict(text="Привет", studio=self.s.pk),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(c.comments.exists())

    def test_theme_and_report(self):
        self.post("theme", text="Тема")
        p = self.s.studiopost_set.get(kind="theme")
        c = Cartoon.objects.create(author=self.a, studio=self.s)
        self.post("enter", id=p.pk, cartoon=c.pk)
        self.assertTrue(p.studiopost_set.filter(cartoon=c).exists())
        self.post("chat", text="Жалоба")
        p = self.s.studiopost_set.get(kind="chat")
        self.post("report", id=p.pk)
        self.post("hide", id=p.pk)
        self.assertNotContains(self.client.get(self.url), "Жалоба")
        self.assertEqual(p.studiopost_set.get().kind, "report")

    def test_repeat_donation(self):
        import uuid

        key = str(uuid.uuid4())
        for _ in range(2):
            self.post("donate", amount=600, token=key)
        self.assertEqual(self.s.balance(), 600)
        self.assertEqual(leaves.balance(self.a), 1400)

    def test_outdated_proposal(self):
        self.post("release", confirm="yes")
        self.post("rules", **preset("joint"))
        self.post("invite", username="friend")
        p = self.s.studiopost_set.get(kind="poll")
        self.post("rules", **preset("vote"))
        newer = self.s.studiopost_set.filter(kind="poll").latest("pk")
        self.post("vote", id=newer.pk, choice="yes")
        self.post("vote", id=p.pk, choice="yes")
        self.assertFalse(self.s.seat_set.filter(user=self.b).exists())

    def test_scheduled_election(self):
        from django.core.management import call_command

        self.s.seat_set.create(user=self.b, candidate=True)
        self.s.rules = preset("vote")
        self.s.protected = False
        self.s.since -= timedelta(days=100)
        self.s.save()
        call_command("studio_clock")
        p = self.s.studiopost_set.get(kind="election")
        self.post("vote", id=p.pk, choice=self.b.pk)
        p.refresh_from_db()
        self.assertIsNotNone(p.ends)
        p.ends = timezone.now() - timedelta(seconds=2)
        p.save()
        call_command("studio_clock")
        self.s.refresh_from_db()
        self.assertEqual(self.s.director, self.b)

    def test_contest(self):
        self.s.rules = preset("vote")
        self.s.rules["method"] = "contest"
        self.s.protected = False
        self.s.since -= timedelta(days=100)
        self.s.save()
        tick(self.s)
        p = self.s.studiopost_set.get(kind="contest")
        c = Cartoon.objects.create(author=self.a, studio=self.s)
        self.post("enter", id=p.pk, cartoon=c.pk)
        p.refresh_from_db()
        p.ends = timezone.now() - timedelta(seconds=1)
        p.save()
        tick(self.s)
        ballot = self.s.studiopost_set.get(kind="election")
        self.assertIn(str(self.a.pk), ballot.data["options"])

    def switch(self):
        self.client.post(reverse("studio_switch"), {"studio": self.s.pk})

    def test_public_identity(self):
        from cartoons.notifications import serialize
        from cartoons.models import Notification

        self.s.seat_set.create(user=self.b)
        self.client.force_login(self.b)
        self.switch()
        c = Cartoon.objects.create(
            author=self.b, title="Проверка", studio=self.s,
        )
        self.client.post(reverse("add_comment", args=[c.pk]),
                         {"text": "Тест"}, content_type="application/json")
        comment = c.comments.get()
        row = Notification.objects.create(
            owner=self.a, actor=self.b, kind="comment",
            cartoon=c, comment=comment,
        )
        self.assertEqual(serialize(row, "")["name"], self.s.name)
        self.client.logout()
        for url in (
            reverse("detail", args=[c.pk]),
            reverse("get_comments", args=[c.pk]),
            self.s.profile_url, self.s.profile_url+"?tab=comments",
        ):
            response = self.client.get(url)
            self.assertNotContains(response, "/user/friend/")
            self.assertNotContains(response, ">friend<")
        self.assertNotContains(self.client.get(reverse(
            "user_profile", args=[self.b.username],
        )+"?tab=album"), c.title)
        self.assertEqual(self.client.get(
            self.s.profile_url+"?tab=favorites",
        ).status_code, 404)

    def test_studio_social(self):
        c = Cartoon.objects.create(author=self.b, title="Тест")
        self.switch()
        self.client.post(reverse("toggle_favorite", args=[c.pk]))
        self.assertTrue(self.s.favorites.filter(pk=c.pk).exists())
        self.assertFalse(c.favorited_by.exists())
        self.assertContains(self.client.get(
            self.s.profile_url+"?tab=favorites",
        ), "Тест")
        self.client.post(reverse("subscription", args=[self.b.pk]),
                         {"action": "subscribe"})
        self.assertTrue(self.s.subscriptions.filter(pk=self.b.pk).exists())
        r = self.client.post(reverse("toggle_cartoon_like", args=[c.pk]))
        self.assertEqual(r.status_code, 403)
        self.assertFalse(c.likes.exists())
        self.client.post(reverse("studio_switch"), {"studio": ""})
        self.client.post(reverse("toggle_cartoon_like", args=[c.pk]))
        self.assertTrue(c.likes.exists())

    def test_denied_switch(self):
        self.client.force_login(self.b)
        r = self.client.post(reverse("studio_switch"), {"studio": self.s.pk})
        self.assertEqual(r.status_code, 404)
        self.assertNotIn("active_studio", self.client.session)

    def test_social_medal(self):
        self.post("donate", amount=1000)
        self.switch()
        c = Cartoon.objects.create(author=self.b, title="Тест")
        self.client.post(reverse("give_medal", args=[c.pk]), {"price": 1000})
        self.assertEqual(c.medals.get().studio, self.s)
        self.assertEqual(leaves.balance(self.a), 1000)
        self.assertEqual(self.s.balance(), 0)

    def test_stale_comment_and_admin(self):
        c = Cartoon.objects.create(author=self.b, title="Тест")
        self.switch()
        url = reverse("add_comment", args=[c.pk])
        response = self.client.post(
            url, {"text": "Личное", "expected_account": "personal"},
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(c.comments.exists())
        self.client.post(url, {
            "text": "Студия", "expected_account": str(self.s.pk),
        }, content_type="application/json")
        self.b.is_staff = True
        self.b.save()
        self.client.force_login(self.b)
        response = self.client.get(reverse("get_comments", args=[c.pk]))
        self.assertContains(response, "artist")

    def test_handle_and_avatar(self):
        self.switch()
        c = Cartoon.objects.create(
            author=self.a, studio=self.s, title="Лого",
            frame_count=2, preview="preview.gif",
        )
        self.post("style", name="Коты", handle="kotiki", avatar=c.pk)
        self.s.refresh_from_db()
        self.assertEqual(self.s.handle, "kotiki")
        self.assertEqual(self.s.avatar_id, c.pk)
        for compact in (True, False):
            card = render_to_string("cartoons/cartoon_card.html", {
                "cartoon": c, "show_author": True, "compact": compact,
            })
            self.assertIn("Коты", card)
            self.assertNotIn("user-avatar", card)
            self.assertNotIn("artist", card)
        self.assertContains(self.client.get(self.s.profile_url),
                            "preview.gif")
        other = Cartoon.objects.create(author=self.a, frame_count=2)
        self.assertEqual(self.post(
            "style", name="Коты", avatar=other.pk,
        ).status_code, 403)

    def test_vote_work_and_avatar(self):
        c = Cartoon.objects.create(
            author=self.a, studio=self.s, title="Лого",
            frame_count=1, preview="test.gif",
        )
        link = reverse("detail", args=[c.pk])
        self.assertContains(self.client.get(link), "Установить аватар")
        self.post("avatar", id=c.pk)
        self.s.refresh_from_db()
        self.assertEqual(self.s.avatar_id, c.pk)
        self.s.rules["works"] = "vote"
        self.s.save()
        for op in ("archive", "restore"):
            self.post(op, id=c.pk)
            p = self.s.studiopost_set.get(kind="poll", ends__isnull=False)
            url = self.url + "?tab=polls"
            self.assertContains(self.client.get(url), link)
            self.post("vote", id=p.pk, choice="yes")
            self.assertContains(self.client.get(url), "Принято")
            self.assertContains(self.client.get(self.url + "?tab=log"), link)
        self.assertContains(
            self.client.get(self.url + "?tab=rules"),
            'role="tooltip"', count=len(self.s.rules),
        )

    def test_chat_files_and_counters(self):
        from io import BytesIO

        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image

        self.s.seat_set.create(user=self.b)
        room = reverse("mail") + f"?room={self.s.pk}"
        status = reverse("notifications") + "?status=1"
        stream = BytesIO()
        Image.new("RGB", (4, 5)).save(stream, "PNG")
        self.client.post(room, dict(op="typing", active="1"))
        self.client.force_login(self.b)
        self.assertContains(self.client.get(room), "печатает")
        self.client.force_login(self.a)
        self.client.post(room, dict(
            op="chat", picture=SimpleUploadedFile("a.png", stream.getvalue())
        ))
        post = self.s.studiopost_set.get(kind="chat")
        picture = reverse("studio_picture", args=[post.pk])
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(status).json()["letters"], 1)
        self.assertEqual(
            self.client.get(picture)["Content-Type"], "image/webp"
        )
        self.client.post(room, dict(op="read", through=post.pk))
        self.assertEqual(self.client.get(status).json()["letters"], 0)
        self.client.force_login(User.objects.create_user("other"))
        self.assertEqual(self.client.get(picture).status_code, 403)

    def test_shared_inbox(self):
        seat = self.s.seat_set.create(user=self.b)
        visitor = User.objects.create_user("reader")
        self.client.force_login(visitor)
        url = reverse("mail") + f"?studio={self.s.pk}"
        box = url + f"&member={visitor.pk}"
        self.client.post(url, dict(op="send", channel=url, text="Письмо"))
        status = reverse("notifications")
        self.client.force_login(self.b)
        self.switch()
        self.assertTrue(self.client.get(status).json()["denied"])
        self.assertContains(self.client.get(reverse("mail")), "Нет доступа")
        seat.correspondent = True
        seat.save()
        self.assertRedirects(
            self.client.get(reverse("mail")), url + "&member=",
        )
        self.assertEqual(self.client.get(status).json()["letters"], 1)
        self.client.post(box, dict(op="typing", active="1"))
        self.s.subscriptions.add(visitor)
        Cartoon.objects.create(author=visitor, title="Проверка")
        inbox = self.client.get(status).json()
        self.assertEqual(inbox["items"][0]["kind"], "publish")
        self.client.post(box, dict(op="ignore"))
        self.assertEqual(self.client.get(status).json()["letters"], 0)
        self.client.force_login(visitor)
        self.client.post(reverse("studio_switch"), {"studio": ""})
        self.assertNotContains(self.client.get(url), "печатает")
        self.client.post(url, dict(op="send", channel=url, text="Скрыто"))
        self.assertNotContains(self.client.get(url), "Скрыто")

    def test_mail_permissions(self):
        seat = self.s.seat_set.create(user=self.b)
        outsider = User.objects.create_user("viewer")
        url = reverse("mail") + f"?studio={self.s.pk}"
        box = url + f"&member={outsider.pk}"
        self.client.force_login(outsider)
        self.client.post(url, dict(op="send", channel=url, text="Письмо"))
        self.assertContains(self.client.get(url), "Письмо")
        self.assertEqual(self.client.get(box).status_code, 403)
        room = reverse("mail") + f"?room={self.s.pk}"
        self.assertEqual(self.client.get(room).status_code, 403)
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(box).status_code, 403)
        self.assertNotContains(self.client.get(room), "Письмо")
        self.client.force_login(self.a)
        self.assertContains(self.client.get(box), "Письмо")
        self.post("correspondent", id=seat.pk, grant="yes")
        self.client.force_login(self.b)
        self.client.post(box, dict(op="send", channel=box, text="Ответ"))
        self.client.force_login(self.a)
        self.post("correspondent", id=seat.pk)
        self.client.force_login(self.b)
        self.assertEqual(self.client.get(box).status_code, 403)
        self.client.force_login(outsider)
        status = reverse("notifications") + "?status=1"
        self.assertEqual(self.client.get(status).json()["letters"], 1)
        last = self.s.studiopost_set.get(kind="outgoing")
        self.client.post(url, dict(op="read", through=last.pk))
        self.assertEqual(self.client.get(status).json()["letters"], 0)
        self.assertContains(self.client.get(url), "Ответ")
        self.assertNotContains(self.client.get(url), "/user/friend/")

    def test_artist_notice(self):
        self.s.seat_set.create(user=self.b)
        r = self.post("artist")
        self.assertEqual(r.url, self.url + "?tab=polls")
        self.assertContains(self.client.get(r.url), "Художник месяца")
        notice = self.b.notification_set.get(kind="studio")
        self.assertEqual(notice.studio_event.kind, "artist")

    def test_studio_badges(self):
        url = reverse("studio_appearance", args=[self.s.pk])
        root = User.objects.create_user("admin", is_superuser=True)
        today = timezone.localdate()
        grant = dict(scary_theme_allowed="0", pumpkin_badge_allowed="1",
                     fan_manual_until=today.isoformat())
        self.assertEqual(self.client.post(url, grant).status_code, 403)
        for badge in ("fan", "pumpkin", "other"):
            response = self.post("style", name="Коты", badge=badge)
            self.assertEqual(response.status_code, 403)
        self.client.force_login(root)
        self.assertContains(self.client.get(self.s.profile_url),
                            'name="fan_manual_until"')
        self.assertEqual(self.client.post(url, grant).status_code, 302)
        self.client.force_login(self.a)
        page = self.client.get(self.url + "?tab=style")
        self.assertContains(page, 'value="pumpkin"')
        self.assertContains(page, 'value="fan"')
        for badge, value in (("pumpkin", True), ("fan", "fan")):
            self.post("style", name="Коты", badge=badge)
            self.s.refresh_from_db()
            self.assertEqual(self.s.badge_value, value)
            self.assertContains(self.client.get(self.s.profile_url),
                                f'class="{badge}-user">Коты</span>')
            r = self.client.get("/wiki/special/users", {
                "id": self.s.handle, "studios": "1",
            })
            self.assertEqual(r.json()["users"][0]["badge"], value)
        self.client.force_login(root)
        grant["fan_manual_until"] = (today - timedelta(days=1)).isoformat()
        self.client.post(url, grant)
        self.s.refresh_from_db()
        self.assertFalse(self.s.badge_value)
        self.s.rules["look"] = "vote"
        self.s.save()
        self.client.force_login(self.a)
        self.post("style", name="Коты", badge="pumpkin")
        poll = self.s.studiopost_set.get(kind="poll")
        self.client.force_login(root)
        grant["pumpkin_badge_allowed"] = "0"
        self.client.post(url, grant)
        self.client.force_login(self.a)
        self.post("vote", id=poll.pk, choice="yes")
        poll.refresh_from_db()
        self.assertEqual(poll.data["outcome"], "Не удалось выполнить")
        self.s.refresh_from_db()
        self.assertFalse(self.s.badge_value)

    def test_studio_profile_access(self):
        profile = self.s.profile_url
        url = reverse("studio_appearance", args=[self.s.pk])
        grant = {"scary_theme_allowed": "1"}
        self.assertNotContains(self.client.get(profile), url)
        self.assertEqual(self.client.post(url, grant).status_code, 403)
        root = User.objects.create_user("root", is_superuser=True)
        self.client.force_login(root)
        self.assertContains(self.client.get(profile), url)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.client.post(url, {}).status_code, 403)
        self.assertRedirects(self.client.post(url, grant), profile)
        self.s.refresh_from_db()
        self.assertTrue(self.s.scary_allowed)
        self.assertFalse(self.s.scary)
        self.s.scary = True
        self.s.save()
        self.client.post(url, {"scary_theme_allowed": "0"})
        self.s.refresh_from_db()
        self.assertFalse(self.s.scary_allowed)
        self.assertFalse(self.s.scary)

    def test_theme_access_and_blocklist(self):
        self.assertNotContains(self.client.get(self.url+"?tab=style"),
                               "Страшная тема")
        self.assertEqual(self.post(
            "style", name="Коты", scary="on",
        ).status_code, 403)
        self.s.scary_allowed = True
        self.s.save()
        self.post("style", name="Коты", scary="on")
        self.s.refresh_from_db()
        self.assertTrue(self.s.scary)
        self.client.force_login(self.b)
        self.post("block")
        settings = reverse("account_settings")+"?tab=blocklist"
        self.assertContains(self.client.get(settings), self.s.profile_url)
        self.client.post(reverse("studio_unblock", args=[self.s.pk]))
        self.assertNotContains(self.client.get(settings), self.s.profile_url)

    def test_studio_mentions(self):
        self.post("style", name="Коты", handle="friend")
        self.s.refresh_from_db()
        self.assertNotEqual(self.s.handle, "friend")
        self.client.post(reverse("update_username"), {
            "username": self.s.handle.upper(),
        })
        self.a.refresh_from_db()
        self.assertEqual(self.a.username, "artist")
        r = self.client.get("/wiki/special/users", {
            "id": self.s.handle, "studios": "1",
        })
        self.assertEqual(r.json()["users"][0]["url"], self.s.profile_url)
