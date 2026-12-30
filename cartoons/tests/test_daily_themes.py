import uuid
from datetime import datetime, timedelta
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from cartoons import daily_themes as daily, leaves
from cartoons.models import (
    Cartoon, CartoonLike, DailyEntry, DailyTheme, DailyThemeClock, LeafEntry,
    SiteSettings,
)
from .helpers import PNG_FRAME
from .test_background_save import form, XHR


@override_settings(RATE_LIMIT_ENABLED=False)
class DailyThemeTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 29, 12, tzinfo=daily.MOSCOW)
        clock = patch("cartoons.daily_themes.timezone.now", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.artist = User.objects.create_user("artist")
        self.other = User.objects.create_user("other")
        self.staff = User.objects.create_user("staff", is_staff=True)
        self.client.force_login(self.artist)
        leaves.transfer(self.artist, 3000, "award", "Тест")

    def propose(self, title="Кот чинит ракету", amount=0, approve=True):
        theme = daily.propose(self.artist, title, amount, uuid.uuid4())
        if approve:
            daily.review(theme.pk, "approve")
        return theme

    def start(self, amount=0):
        theme = self.propose(amount=amount)
        daily.advance()
        theme.refresh_from_db()
        return theme

    def cartoon(self, author=None, frames=10):
        return Cartoon.objects.create(
            author=author or self.artist, title="Мульт", frame_count=frames,
        )

    def vote(self, cartoon, user):
        self.now += timedelta(seconds=1)
        return CartoonLike.objects.create(cartoon=cartoon, user=user)

    def test_pool_privacy_and_moderation(self):
        key = uuid.uuid4()
        data = {"title": "Секретная тема", "amount": 800, "key": key}
        url = reverse("daily_propose")
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(self.client.post(url, data).status_code, 302)
        theme = DailyTheme.objects.get(request_key=key)
        self.assertEqual(leaves.balance(self.artist), 2200)
        self.assertEqual(daily.reserved(), 800)
        self.assertContains(
            self.client.get(reverse("daily_pool")), theme.title,
        )
        self.client.force_login(self.other)
        self.assertNotContains(
            self.client.get(reverse("daily_pool")), theme.title,
        )
        self.assertNotContains(
            self.client.get(reverse("daily_archive")), theme.title,
        )
        detail = reverse("daily_detail", args=[theme.pk])
        self.assertEqual(self.client.get(detail).status_code, 404)
        review = reverse("daily_review", args=[theme.pk])
        self.assertEqual(self.client.post(review, {
            "action": "approve",
        }).status_code, 403)
        self.client.force_login(self.staff)
        self.assertContains(
            self.client.get(reverse("daily_pool")), theme.title,
        )
        self.assertEqual(self.client.post(review, {
            "action": "reject",
        }).status_code, 302)
        self.client.post(review, {"action": "reject"})
        self.assertEqual(leaves.balance(self.artist), 3000)
        self.assertEqual(daily.reserved(), 0)
        self.assertNotContains(
            self.client.get(reverse("daily_pool")), theme.title,
        )
        theme.refresh_from_db()
        self.assertEqual(theme.status, DailyTheme.REJECTED)

    def test_insufficient_and_invalid_donation(self):
        for amount in (-1, 3001):
            response = self.client.post(reverse("daily_propose"), {
                "title": "Летящий дом", "amount": amount, "key": uuid.uuid4(),
            })
            self.assertEqual(response.status_code, 400)
        self.assertFalse(DailyTheme.objects.exists())
        self.assertEqual(leaves.balance(self.artist), 3000)

    def test_random_only_approved_and_once_per_day(self):
        pending = self.propose("Тайная тема", approve=False)
        first = self.propose("Первая тема")
        second = self.propose("Вторая тема")
        with patch("cartoons.daily_themes.random.choice",
                   side_effect=lambda values: values[-1]) as choose:
            call_command("sync_daily_themes")
            call_command("sync_daily_themes")
        self.assertEqual(choose.call_count, 1)
        self.assertEqual(set(choose.call_args.args[0]), {first.pk, second.pk})
        theme = daily.current()
        self.assertEqual(theme.fund, 2000)
        self.assertNotEqual(theme.pk, pending.pk)
        self.assertEqual(daily.reserved(), 2000)
        self.assertContains(
            self.client.get(reverse("editor_create")), theme.title,
        )
        self.assertNotContains(
            self.client.get(reverse("editor_create")), pending.title,
        )
        self.assertContains(
            self.client.get(reverse("daily_archive")), theme.title,
        )
        self.assertContains(
            self.client.get(reverse("daily_detail", args=[theme.pk])),
            "Призовой фонд",
        )

    def test_empty_day_is_not_reselected(self):
        daily.advance()
        self.assertIsNone(daily.current())
        self.assertContains(self.client.get(reverse("editor_create")),
                            "Сегодня темы дня нет")
        self.propose()
        daily.advance()
        self.assertIsNone(daily.current())
        self.now += timedelta(days=1)
        daily.advance()
        self.assertIsNotNone(daily.current())

    def test_boost_replay_and_deadline(self):
        theme = self.start(200)
        leaves.transfer(self.other, 1000, "award", "Тест")
        self.client.force_login(self.other)
        url = reverse("daily_boost", args=[theme.pk])
        self.assertContains(self.client.get(url), "2200")
        data = {"amount": 800, "key": uuid.uuid4()}
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(self.client.post(url, data).status_code, 302)
        theme.refresh_from_db()
        self.assertEqual(theme.fund, 3000)
        self.assertEqual(leaves.balance(self.artist), 2800)
        self.assertEqual(leaves.balance(self.other), 200)
        self.assertEqual(daily.reserved(), 3000)
        response = self.client.get(reverse("treasury"))
        self.assertEqual(response.context["daily_reserved"], 3000)
        self.now += timedelta(days=1)
        self.assertEqual(self.client.post(url, data).status_code, 400)

    def test_submission_validation_and_exclusion(self):
        old = self.cartoon()
        self.now += timedelta(days=1)
        theme = self.start()
        short = self.cartoon(frames=9)
        foreign = self.cartoon(self.other)
        good = self.cartoon()

        def url(cartoon):
            return reverse("daily_submit", args=[cartoon.pk])

        for cartoon in (old, short, foreign):
            self.client.post(url(cartoon), {"theme": theme.pk})
        self.assertFalse(DailyEntry.objects.exists())
        self.client.post(url(good), {"theme": theme.pk + 1})
        self.assertFalse(DailyEntry.objects.exists())
        response = self.client.post(url(good), {
            "theme": theme.pk,
        }, follow=True)
        self.assertContains(response, "Мульт отправлен на тему дня")
        self.client.post(url(self.cartoon()), {"theme": theme.pk})
        self.assertEqual(DailyEntry.objects.count(), 1)
        entry = DailyEntry.objects.get()
        detail = reverse("daily_detail", args=[theme.pk])
        self.assertContains(self.client.get(detail), "daily-theme-card")
        self.assertContains(self.client.get(detail), "Мульт")
        self.assertContains(self.client.get(reverse("detail", args=[good.pk])),
                            theme.title)
        exclude_url = reverse("daily_exclude", args=[entry.pk])
        self.assertEqual(self.client.post(exclude_url).status_code, 403)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.post(exclude_url).status_code, 302)
        entry.refresh_from_db()
        self.assertTrue(entry.excluded)
        self.assertNotContains(self.client.get(detail), "Зачтено лайков:")

    def test_studio_prize_only_once(self):
        from cartoons.models import Studio

        studio = Studio.objects.create(name="Студия")
        theme = self.start(2)
        c = self.cartoon()
        c.studio = studio
        c.save()
        self.now += timedelta(seconds=1)
        daily.submit(self.artist, c.pk, theme.pk)
        self.vote(c, self.other)
        self.now = daily.start_of(theme.day + timedelta(days=2))
        daily.advance()
        daily.advance()
        self.assertEqual(studio.balance(), theme.fund)
        self.assertEqual(leaves.balance(self.artist), 2998)

    def test_distribution_snapshot_and_idempotence(self):
        theme = self.start(2)
        first = self.cartoon()
        second = self.cartoon(self.other)
        self.vote(first, self.other)  # before submission: not counted
        self.now += timedelta(seconds=1)
        daily.submit(self.artist, first.pk, theme.pk)
        daily.submit(self.other, second.pk, theme.pk)
        self.vote(first, self.artist)  # self vote
        self.vote(first, self.staff)
        self.vote(second, self.artist)
        self.vote(second, self.staff)
        self.now += timedelta(days=1)
        daily.advance()
        theme.refresh_from_db()
        self.assertIsNone(theme.settled_at)
        self.now = daily.start_of(theme.day + timedelta(days=2))
        # Late likes are ordinary likes, not contest votes.
        self.vote(first, User.objects.create_user("late"))
        # An unlike before cron still freezes the votes first.
        self.client.force_login(self.staff)
        response = self.client.post(reverse("toggle_cartoon_like", args=[
            first.pk,
        ]))
        self.assertFalse(response.json()["liked"])
        daily.advance()
        daily.advance()
        theme.refresh_from_db()
        first_entry = DailyEntry.objects.get(cartoon=first)
        second_entry = DailyEntry.objects.get(cartoon=second)
        self.assertIsNotNone(theme.settled_at)
        self.assertEqual((first_entry.votes, second_entry.votes), (1, 2))
        self.assertEqual((first_entry.prize, second_entry.prize), (667, 1335))
        self.assertEqual(first_entry.prize + second_entry.prize, theme.fund)
        self.assertEqual(
            LeafEntry.objects.filter(kind="daily_prize").count(), 2,
        )
        self.assertEqual(daily.reserved(), 0)
        self.assertEqual(leaves.balance(self.artist), 2998 + 667)
        self.assertEqual(leaves.balance(self.other), 1335)
        self.assertContains(self.client.get(reverse("daily_detail", args=[
            theme.pk,
        ])), "1335 листиков")

    def test_carry_survives_empty_days_and_deletion(self):
        theme = self.start(1000)
        cartoon = self.cartoon()
        daily.submit(self.artist, cartoon.pk, theme.pk)
        self.vote(cartoon, self.other)
        cartoon.delete()
        self.assertTrue(DailyEntry.objects.filter(
            theme=theme, author=self.artist, cartoon__isnull=True,
        ).exists())
        self.now += timedelta(days=2)
        daily.advance()
        theme.refresh_from_db()
        self.assertTrue(theme.carried_out)
        self.assertEqual(DailyThemeClock.objects.get(pk=1).carry, 3000)
        self.assertEqual(daily.reserved(), 3000)
        self.now += timedelta(days=1)
        new = self.start(100)
        self.assertEqual(new.fund, 5100)
        self.assertEqual(DailyThemeClock.objects.get(pk=1).carry, 0)
        self.assertEqual(daily.reserved(), 5100)

    @override_settings(RATE_LIMIT_ENABLED=True)
    def test_form_csrf_and_enabled_rate_limit(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.artist)
        url = reverse("daily_propose")
        data = {"title": "Солнце танцует", "amount": 0, "key": uuid.uuid4()}
        self.assertEqual(client.post(url, data).status_code, 403)
        self.assertEqual(client.get(url).status_code, 200)
        data["csrfmiddlewaretoken"] = client.cookies["csrftoken"].value
        self.assertEqual(client.post(url, data).status_code, 302)
        self.assertEqual(DailyTheme.objects.count(), 1)

    def test_overlapping_days_and_excluded_votes(self):
        first = self.start()
        accepted = self.cartoon()
        excluded = self.cartoon(self.other)
        daily.submit(self.artist, accepted.pk, first.pk)
        daily.submit(self.other, excluded.pk, first.pk)
        self.vote(excluded, self.staff)
        self.vote(accepted, self.artist)
        daily.exclude(DailyEntry.objects.get(cartoon=excluded).pk)
        self.now += timedelta(days=1)
        second = self.start()
        with self.assertRaises(daily.ContestError):
            daily.submit(self.artist, self.cartoon().pk, first.pk)
        first.refresh_from_db()
        self.assertIsNone(first.settled_at)
        self.now += timedelta(days=1)
        third = self.start()
        first.refresh_from_db()
        self.assertTrue(first.carried_out)
        second.refresh_from_db()
        self.assertEqual(second.fund, 2000)
        self.assertEqual(third.fund, 4000)
        self.assertEqual(daily.reserved(), 6000)
        self.assertFalse(LeafEntry.objects.filter(kind="daily_prize").exists())

    def test_archive_pagination_and_private_proposals(self):
        for offset in range(1, 23):
            DailyTheme.objects.create(
                title=f"Тема {offset}", status=DailyTheme.SELECTED,
                day=daily.day_at(self.now) - timedelta(days=offset),
            )
        private = self.propose("Тайная тема", approve=False)
        first = self.client.get(reverse("daily_archive"))
        self.assertEqual(len(first.context["page"]), 20)
        second = self.client.get(reverse("daily_archive"), {"page": 2})
        self.assertEqual(len(second.context["page"]), 2)
        self.assertNotContains(first, private.title)
        self.assertNotContains(second, private.title)

    def test_edit_cannot_reduce_entry_below_ten_frames(self):
        theme = self.start()
        with TemporaryDirectory() as root, self.settings(MEDIA_ROOT=root):
            response = self.client.post(reverse("editor_create"), form(
                "Участник", [PNG_FRAME] * 10,
            ), **XHR)
            self.assertEqual(response.status_code, 200)
            cartoon = Cartoon.objects.get(title="Участник")
            daily.submit(self.artist, cartoon.pk, theme.pk)
            url = reverse("editor_edit", args=[cartoon.pk])
            response = self.client.post(url, form(
                "Изменённый", [PNG_FRAME] * 9,
            ), **XHR)
            self.assertEqual(response.status_code, 400)
            self.assertIn("10 кадров", response.json()["error"])
            cartoon.refresh_from_db()
            self.assertEqual(cartoon.frame_count, 10)
            self.assertEqual(cartoon.title, "Участник")
            daily.exclude(DailyEntry.objects.get(cartoon=cartoon).pk)
            response = self.client.post(url, form(
                "Изменённый", [PNG_FRAME] * 9,
            ), **XHR)
            self.assertEqual(response.status_code, 200)

    def test_base_fund_admin_changes_only_future_themes(self):
        first = self.start()
        root = User.objects.create_superuser("root")
        self.client.force_login(root)
        url = reverse("admin:cartoons_sitesettings_changelist")
        self.assertContains(self.client.get(url, follow=True), "2000")
        setting = SiteSettings.objects.get(pk=1)
        setting.default_avatar_gif = "avatars/existing.gif"
        setting.save(update_fields=["default_avatar_gif"])
        change = reverse("admin:cartoons_sitesettings_change", args=[1])
        self.assertEqual(self.client.post(change, {
            "daily_theme_base_fund": 3456, "_save": "Save",
        }).status_code, 302)
        setting.refresh_from_db()
        self.assertEqual(setting.daily_theme_base_fund, 3456)
        self.assertEqual(setting.default_avatar_gif.name,
                         "avatars/existing.gif")
        first.refresh_from_db()
        self.assertEqual(first.fund, 2000)
        self.assertContains(self.client.get(reverse("daily_propose")), "3456")
        daily.advance()
        first.refresh_from_db()
        self.assertEqual(first.fund, 2000)
        self.now += timedelta(days=1)
        second = self.start(100)
        self.assertEqual(second.fund, 3556)

    def test_base_fund_admin_permissions_and_validation(self):
        setting = SiteSettings.objects.create()
        self.client.force_login(self.staff)
        url = reverse("admin:cartoons_sitesettings_changelist")
        change = reverse("admin:cartoons_sitesettings_change", args=[1])
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(change, {
            "daily_theme_base_fund": 1,
        }).status_code, 403)
        self.client.force_login(User.objects.create_superuser("root"))
        for invalid in (-1, 10**12 + 1, "1.5"):
            response = self.client.post(change, {
                "daily_theme_base_fund": invalid, "_save": "Save",
            })
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.context["adminform"].form.errors)
            setting.refresh_from_db()
            self.assertEqual(setting.daily_theme_base_fund, 2000)
        self.assertEqual(self.client.post(change, {
            "daily_theme_base_fund": 0, "_save": "Save",
        }).status_code, 302)
        self.assertEqual(daily.base_fund(), 0)
        self.assertEqual(self.start().fund, 0)
