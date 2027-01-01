import uuid

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from cartoons import leaves, trump
from cartoons.models import Cartoon
from .helpers import PNG_FRAME


class SuperTagTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("artist", is_staff=True)
        self.client.force_login(self.user)
        leaves.transfer(self.user, 50, "award", "Тест")
        self.one = Cartoon.objects.create(
            author=self.user, title="Старый", frames_data=[PNG_FRAME],
        )
        self.both = Cartoon.objects.create(
            author=self.user, title="Новый", frames_data=[PNG_FRAME],
            sound={"clips": [{"volume": 0}]},
        )
        self.other = Cartoon.objects.create(
            author=self.user, title="Другой", frames_data=[PNG_FRAME] * 2,
            tags=["1", "Со звуком"],
        )

    def results(self, **params):
        response = self.client.get(reverse("search"), params)
        return list(response.context["cartoons"])

    def test_filters(self):
        self.assertEqual(self.results(tag="1"), [self.other])
        self.assertEqual(self.results(super="sound"), [self.both])
        self.assertEqual(self.results(super="one"), [self.both, self.one])
        self.assertEqual(self.results(super="one", exsuper="sound"), [
            self.one,
        ])
        self.assertEqual(self.results(super="sound", tag="1", mode="or"), [
            self.other, self.both,
        ])
        self.assertEqual(self.results(super="sound", tag="1", mode="and"), [])
        self.one.frames_data = [PNG_FRAME] * 2
        self.one.save()
        self.assertEqual(self.results(super="one"), [self.both])

    def test_slots(self):
        regular = trump.purchase(self.user, self.both.pk, 12, uuid.uuid4())
        with self.assertRaises(trump.BidError):
            trump.purchase(
                self.user, self.other.pk, 1, uuid.uuid4(), single=True,
            )
        response = self.client.post(reverse("trump_place") + "?slot=1", {
            "amount": 1, "cartoon": self.one.pk, "key": uuid.uuid4(),
        })
        self.assertRedirects(response, reverse("trump_place") + "?slot=1")
        self.assertEqual(leaves.balance(self.user), 37)
        first, second = self.results(super="one")
        self.assertEqual([first, second], [self.one, self.both])
        self.assertTrue(first.single_trump)
        self.assertTrue(second.regular_trump)
        self.assertEqual(self.results(super="one", q="Новый"), [self.both])
        feed = self.client.get(reverse("feed"), {"super": "one"})
        self.assertIn(f"cartoon={self.one.pk}", feed.url)
        self.assertIn("super=one", feed.url)
        self.assertContains(self.client.get(feed.url), "Козырное место 1")
        trump.remove(self.user, trump.active(single=True).pk, single=True)
        self.assertEqual(trump.active(), regular)
        self.assertIsNone(trump.active(single=True))
