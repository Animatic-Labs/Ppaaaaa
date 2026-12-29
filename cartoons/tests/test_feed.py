from datetime import timedelta
import uuid

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from cartoons import leaves, trump
from cartoons.models import (
    Cartoon, CartoonLike, CartoonView, UserPreference,
)


class IndexSortTests(TestCase):
    """Регрессионные тесты подсчёта лайков/просмотров через Subquery
    в index() - раньше две аннотации Count() с join к разным
    related-таблицам в одном запросе давали декартово произведение
    строк, которое резко замедлялось по мере накопления лайков и
    просмотров (см. get_recommendations() ниже - та же проблема,
    замерено ~7с/запрос на 300 мультов x 60 лайков x 60 просмотров
    против ~30мс после исправления). Эти тесты проверяют только
    корректность, не скорость - замеры времени в CI ненадёжны."""

    def setUp(self):
        self.author = User.objects.create_user('feed_author', password='x')
        self.liker1 = User.objects.create_user('feed_liker1', password='x')
        self.liker2 = User.objects.create_user('feed_liker2', password='x')

        self.old_liked = Cartoon.objects.create(
            title='old but liked', author=self.author)
        self.new_unliked = Cartoon.objects.create(
            title='new unliked', author=self.author)

        CartoonLike.objects.create(cartoon=self.old_liked, user=self.liker1)
        CartoonLike.objects.create(cartoon=self.old_liked, user=self.liker2)

        CartoonView.objects.create(
            cartoon=self.old_liked, user=self.liker1)
        CartoonView.objects.create(
            cartoon=self.old_liked, user=self.liker2)
        CartoonView.objects.create(
            cartoon=self.new_unliked, user=self.liker1)

    def test_popular_sort_orders_by_like_count(self):
        resp = self.client.get(reverse('index'), {'sort': 'popular'})
        titles = [c.title for c in resp.context['cartoons']]
        self.assertEqual(
            titles.index('old but liked'), 0,
            'more-liked cartoon should sort first')

    def test_repository_link_points_to_organization(self):
        response = self.client.get(reverse('index'))
        self.assertContains(
            response, 'href="https://github.com/Animatic-Labs/Ppaaaaa"',
        )

    def test_unique_views_count_is_correct(self):
        resp = self.client.get(reverse('index'), {'sort': 'popular'})
        by_title = {c.title: c for c in resp.context['cartoons']}
        self.assertEqual(by_title['old but liked'].unique_views_count, 2)
        self.assertEqual(by_title['new unliked'].unique_views_count, 1)

    def test_trending_excludes_old_likes(self):
        old_liked_cartoon2 = Cartoon.objects.create(
            title='old like only', author=self.author)
        old_like = CartoonLike.objects.create(
            cartoon=old_liked_cartoon2, user=self.liker1)
        old_like.created_at = timezone.now() - timedelta(days=30)
        old_like.save(update_fields=['created_at'])

        resp = self.client.get(reverse('index'), {'sort': 'trending'})
        by_title = {c.title: c for c in resp.context['cartoons']}
        # у 'old but liked' 2 свежих лайка (созданы только что),
        # у 'old like only' лайк 30-дневной давности - тренды
        # (окно 7 дней) не должны его засчитывать.
        self.assertEqual(by_title['old but liked'].recent_likes, 2)
        self.assertEqual(by_title['old like only'].recent_likes, 0)


class RecommendationsTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_user('rec_author', password='x')
        self.liker = User.objects.create_user('rec_liker', password='x')
        self.current = Cartoon.objects.create(
            title='current', author=self.author)
        self.popular = Cartoon.objects.create(
            title='popular one', author=self.author)
        self.plain = Cartoon.objects.create(
            title='plain one', author=self.author)
        CartoonLike.objects.create(cartoon=self.popular, user=self.liker)
        CartoonView.objects.create(cartoon=self.popular, user=self.liker)
        CartoonView.objects.create(cartoon=self.popular, user=self.author)

    def test_excludes_current_cartoon(self):
        resp = self.client.get(
            reverse('get_recommendations', args=[self.current.pk]),
            {'sort': 'popular'})
        self.assertEqual(resp.status_code, 200)
        html = resp.json()['html']
        self.assertNotIn('current', html)
        self.assertIn('popular one', html)

    def test_popular_ranks_liked_cartoon_first(self):
        resp = self.client.get(
            reverse('get_recommendations', args=[self.current.pk]),
            {'sort': 'popular'})
        html = resp.json()['html']
        self.assertLess(html.index('popular one'), html.index('plain one'))

    def test_author_filter_only_shows_same_author_cartoons(self):
        other_author = User.objects.create_user('rec_other', password='x')
        Cartoon.objects.create(title='by someone else', author=other_author)

        resp = self.client.get(
            reverse('get_recommendations', args=[self.current.pk]),
            {'sort': 'new', 'filter': 'author'})
        html = resp.json()['html']
        self.assertNotIn('by someone else', html)
        self.assertIn('popular one', html)

    def test_no_has_next_when_ten_or_fewer_results(self):
        resp = self.client.get(
            reverse('get_recommendations', args=[self.current.pk]),
            {'sort': 'new'})
        data = resp.json()
        self.assertFalse(data['has_next'])
        self.assertFalse(data['empty'])

    def test_pagination_across_pages(self):
        for i in range(15):
            Cartoon.objects.create(title=f'extra {i}', author=self.author)
        # 15 extra + popular + plain = 17 кандидатов всего

        resp1 = self.client.get(
            reverse('get_recommendations', args=[self.current.pk]),
            {'sort': 'new', 'page': 1})
        data1 = resp1.json()
        self.assertTrue(data1['has_next'])
        self.assertEqual(data1['html'].count('<a href="/cartoon/'), 10)

        resp2 = self.client.get(
            reverse('get_recommendations', args=[self.current.pk]),
            {'sort': 'new', 'page': 2})
        data2 = resp2.json()
        self.assertFalse(data2['has_next'])
        self.assertEqual(data2['html'].count('<a href="/cartoon/'), 7)

    def test_pagination_no_duplicate_or_missing_items(self):
        titles = [f'extra {i}' for i in range(15)]
        for t in titles:
            Cartoon.objects.create(title=t, author=self.author)

        seen = []
        for page in (1, 2):
            resp = self.client.get(
                reverse('get_recommendations', args=[self.current.pk]),
                {'sort': 'new', 'page': page})
            seen.append(resp.json()['html'])

        combined = ''.join(seen)
        for t in titles + ['popular one', 'plain one']:
            self.assertEqual(
                combined.count(f'title="{t}"'), 1,
                f'{t!r} should appear exactly once across both pages')

    def test_default_excludes_anonymous_and_all_is_explicit(self):
        Cartoon.objects.create(title="anonymous work")
        url = reverse("get_recommendations", args=[self.current.pk])
        self.client.force_login(self.liker)
        self.assertNotIn("anonymous work", self.client.get(url).json()["html"])
        response = self.client.get(url, {"filter": "all"})
        self.assertIn("anonymous work", response.json()["html"])
        self.assertEqual(UserPreference.objects.get(
            user=self.liker,
        ).rec_filter, "all")
        detail = self.client.get(reverse("detail", args=[self.current.pk]))
        self.assertEqual(detail.context["rec_filter"], "all")

    def test_unseen_trump_first_but_not_after_view(self):
        leaves.transfer(self.liker, 100, "award", "Test")
        trump.purchase(self.liker, self.plain.pk, 10, uuid.uuid4())
        url = reverse("get_recommendations", args=[self.current.pk])
        guest = Client()
        html = guest.get(url, {"sort": "popular"}).json()["html"]
        self.assertLess(html.index("plain one"), html.index("popular one"))
        self.assertIn("compact-trump", html)
        guest.get(reverse("detail", args=[self.plain.pk]))
        html = guest.get(url, {"sort": "popular"}).json()["html"]
        self.assertGreater(html.index("plain one"), html.index("popular one"))
        self.assertNotIn("compact-trump", html)

    def test_seen_recommendations_remain_after_unseen_for_both_viewers(self):
        url = reverse("get_recommendations", args=[self.current.pk])
        for client in (Client(), self.client):
            if client is self.client:
                client.force_login(self.liker)
            client.get(reverse("detail", args=[self.popular.pk]))
            html = client.get(url, {"sort": "popular"}).json()["html"]
            self.assertLess(html.index("plain one"),
                            html.index("popular one"))
            client.get(reverse("detail", args=[self.plain.pk]))
            html = client.get(url, {"sort": "popular"}).json()["html"]
            self.assertIn("plain one", html)
            self.assertIn("popular one", html)


class SequentialFeedTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_user("sequence-author")
        self.viewer = User.objects.create_user("sequence-viewer")
        self.old = Cartoon.objects.create(
            title="Old liked", author=self.author,
        )
        self.new = Cartoon.objects.create(
            title="New work", author=self.author,
        )
        self.anonymous = Cartoon.objects.create(title="Anonymous work")
        CartoonLike.objects.create(cartoon=self.old, user=self.author)
        self.url = reverse("feed")

    def open_feed(self, client=None, **params):
        return (client or self.client).get(self.url, params, follow=True)

    def test_authenticated_defaults_and_detail_views(self):
        self.client.force_login(self.viewer)
        first = self.open_feed()
        self.assertEqual(first.context["feed_sort"], "trending_24h")
        self.assertEqual(first.context["cartoon"], self.old)
        self.assertContains(first, 'id="cartoon-like-btn"')
        self.assertNotContains(first, 'id="rec-container"')
        self.assertNotContains(first, 'src="/static/cartoons/js/comments.js')
        self.assertContains(first, "Перейти на страницу мульта")
        self.old.refresh_from_db()
        self.assertEqual(self.old.views_count, 1)
        self.assertTrue(CartoonView.objects.filter(
            cartoon=self.old, user=self.viewer,
        ).exists())
        self.client.get(reverse("detail", args=[self.new.pk]))
        exhausted = self.open_feed()
        self.assertIsNone(exhausted.context.get("cartoon"))
        self.assertContains(exhausted, "Новых мультов пока нет")

    def test_guest_history_navigation_and_sort_change(self):
        first = self.open_feed()
        self.assertEqual(first.context["feed_sort"], "new")
        self.assertEqual(first.context["cartoon"], self.new)
        self.assertIsNone(first.context["feed_previous"])
        second = self.client.get(first.context["feed_next"], follow=True)
        self.assertEqual(second.context["cartoon"], self.old)
        back = self.client.get(second.context["feed_previous"])
        self.assertEqual(back.context["cartoon"], self.new)
        forward = self.client.get(back.context["feed_next"])
        self.assertEqual(forward.context["cartoon"], self.old)
        self.assertIsNone(self.open_feed(sort="popular").context.get(
            "cartoon",
        ))
        published = Cartoon.objects.create(
            title="Just published", author=self.author,
        )
        self.assertEqual(self.open_feed().context["cartoon"], published)
        self.assertEqual(CartoonView.objects.count(), 0)
        self.new.refresh_from_db()
        self.assertEqual(self.new.views_count, 2)
        self.assertEqual(
            self.open_feed(Client()).context["cartoon"], published,
        )

    def test_trump_priority_and_anonymous_exclusion(self):
        leaves.transfer(self.viewer, 100, "award", "Test")
        trump.purchase(self.viewer, self.old.pk, 10, uuid.uuid4())
        response = self.open_feed(sort="new")
        self.assertEqual(response.context["cartoon"], self.old)
        self.assertTrue(response.context["feed_trump"])
        self.assertEqual(self.open_feed().context["cartoon"], self.new)
        trump.purchase(self.viewer, self.anonymous.pk, 11, uuid.uuid4())
        guest = Client()
        self.assertEqual(self.open_feed(guest).context["cartoon"], self.new)

    def test_cannot_open_anonymous_or_arbitrary_seen_cartoon(self):
        self.client.force_login(self.viewer)
        self.client.get(reverse("detail", args=[self.old.pk]))
        response = self.open_feed(cartoon=self.anonymous.pk)
        self.assertEqual(response.context["cartoon"], self.new)
        response = self.open_feed(cartoon=self.old.pk)
        self.assertIsNone(response.context.get("cartoon"))
