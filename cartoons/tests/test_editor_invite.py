from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from cartoons.models import Cartoon


class EditorInviteTests(TestCase):
    def test_only_guests_see_invite_on_detail(self):
        author = User.objects.create_user("invite_author")
        cartoon = Cartoon.objects.create(title="Мульт", author=author)
        url = reverse("detail", args=[cartoon.pk])
        image = "editor-invite.webp"
        guest = self.client.get(url)
        self.assertContains(guest, image, count=1)
        html = guest.content.decode()
        start = html.index(image)
        link = html[html.rindex("<a ", 0, start):start]
        self.assertIn(f'href="{reverse("editor_create")}"', link)
        self.assertLess(start, html.index("Рекомендации"))
        self.assertNotContains(self.client.get(reverse("feed")), image)
        self.client.force_login(author)
        self.assertNotContains(self.client.get(url), image)
