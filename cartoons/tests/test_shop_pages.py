import os
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse


class ShopPages(TestCase):
    @patch.dict(os.environ, LEAF_PAY="", LEAF_CLIENT="")
    def test_guest_pages(self):
        for page in ("offer", "refunds", "contacts", "services"):
            response = self.client.get(reverse("leaf_" + page))
            self.assertContains(response, "ppaaaaa@ppaaaaa.ru")
            self.assertContains(response, "/leaves/offer/")
            self.assertNotContains(response, "Разовая покупка на Бусти")
        self.assertContains(response, "5000 листиков")
        self.assertContains(response, "феврале 2027 года")
        self.assertContains(response, "1000 листиков в месяц")
        self.assertContains(response, "cartoons/fan.png")
        self.assertContains(response, "Привязывать Discord необязательно")
        self.assertContains(response, "администратору на Бусти")
        self.assertNotContains(response, "Проверка роли Discord")
        self.assertNotContains(response, "пока недоступны")

    @override_settings(
        LEAF_SELLER_NAME="Имя <test>", LEAF_SELLER_INN="000000000000",
        LEAF_SELLER_CITY="Город", LEAF_SELLER_PHONE="+70000000000",
        LEAF_BOOSTY_PURCHASE_URL="https://boosty.to/ppaaaaa/posts/example",
    )
    def test_configured(self):
        response = self.client.get(reverse("leaf_offer"))
        self.assertContains(response, "Имя &lt;test&gt;")
        self.assertContains(response, "ИНН 000000000000")
        self.assertContains(response, "24 часов")
        with self.settings(LEAF_BOOSTY_PURCHASE_URL="https://example.org/"):
            response = self.client.get(reverse("leaf_services"))
            self.assertNotContains(response, "Разовая покупка на Бусти")
