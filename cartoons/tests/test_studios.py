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
        self.assertNotContains(self.client.get(self.url), "секрет")
        self.post("join")
        self.assertContains(self.client.get(self.url), "секрет")
        self.assertEqual(self.post("close").status_code, 403)
        self.post("leave")
        self.assertNotContains(self.client.get(self.url), "секрет")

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
        data = dict(text="Привет", studio=self.s.pk)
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
            response = self.client.post(
                reverse("editor_create"), form(studio=self.s.pk), **XHR,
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
