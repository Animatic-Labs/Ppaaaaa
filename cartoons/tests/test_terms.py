from django.test import TestCase
from django.urls import reverse


class TermsTests(TestCase):
    def test_public_terms_and_notice(self):
        for name in ("terms", "privacy_policy"):
            with self.subTest(name=name):
                response = self.client.get(reverse(name))
                self.assertContains(response, 'href="/terms/"')
                self.assertContains(response, 'data-version="01.01.2027-2"')
                self.assertContains(response, 'id="cookieBannerOk"')
        terms = self.client.get("/terms/")
        self.assertContains(terms, "Редакция от 01.01.2027")
        self.assertContains(terms, "нескольким людям запрещено")
        self.assertContains(terms, "10 000 листиков")
        self.assertContains(terms, "название и аватарка студии")
        self.assertContains(terms, "У студии нет собственного пароля")
        self.assertContains(terms, "отдельное продолжение")
        self.assertContains(terms, "менять, удалять и переставлять")
        self.assertContains(terms, "в любом формате")
        self.assertContains(terms, "Мы указываем никнеймы авторов")
