from io import BytesIO
from tempfile import TemporaryDirectory

from django.core.files.base import ContentFile
from django.core.management import call_command
from PIL import Image

from cartoons.social import paths
from django.contrib.auth.models import User
from django.test import TestCase, override_settings
from django.urls import reverse

from cartoons.models import Cartoon, Studio


@override_settings(SITE_URL='https://example.test')
class OpenGraphTagsTests(TestCase):
    def setUp(self):
        self.author = User.objects.create_user('og_author', password='x')

    def test_og_tags_present_with_description(self):
        cartoon = Cartoon.objects.create(
            title='My Cartoon', author=self.author,
            description='A fun little animation')
        resp = self.client.get(reverse('detail', args=[cartoon.pk]))
        content = resp.content.decode()
        self.assertIn(
            '<meta property="og:title" content="My Cartoon">', content)
        self.assertIn('A fun little animation', content)
        self.assertIn(
            f'<meta property="og:url" content="https://example.test'
            f'{reverse("detail", args=[cartoon.pk])}">', content)
        self.assertIn(
            'twitter:card" content="summary_large_image"', content)

    def test_og_description_falls_back_when_no_description(self):
        cartoon = Cartoon.objects.create(
            title='No Desc', author=self.author)
        resp = self.client.get(reverse('detail', args=[cartoon.pk]))
        content = resp.content.decode()
        self.assertIn('No Desc', content)
        self.assertIn('og_author', content)

    def test_og_image_points_to_absolute_gif_url_when_preview_exists(self):
        cartoon = Cartoon.objects.create(
            title='With preview', author=self.author)
        cartoon.preview.name = 'cartoons/gifs/fake.gif'
        cartoon.save(update_fields=['preview'])
        resp = self.client.get(reverse('detail', args=[cartoon.pk]))
        content = resp.content.decode()
        self.assertIn(
            'og:image" content="https://example.test/media/'
            'cartoons/gifs/fake.gif"', content)
        self.assertIn('og:image:type" content="image/gif"', content)

    def test_no_og_image_tag_when_no_preview(self):
        cartoon = Cartoon.objects.create(title='No preview',
                                         author=self.author)
        resp = self.client.get(reverse('detail', args=[cartoon.pk]))
        content = resp.content.decode()
        self.assertNotIn('property="og:image"', content)

    def make_preview(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.enterContext(override_settings(MEDIA_ROOT=folder.name))
        item = Cartoon.objects.create(title="Тест", author=self.author)
        data = BytesIO()
        frames = [Image.new("RGB", (700, 420), c) for c in ("red", "blue")]
        frames[0].save(
            data, "GIF", save_all=True, append_images=frames[1:],
            duration=120, loop=0,
        )
        item.preview.save("test.gif", ContentFile(data.getvalue()))
        call_command("build_social")
        return item

    def test_cards(self):
        item = self.make_preview()
        jpg, gif, small = paths(item)
        for name, limit in ((gif, 1000000), (small, 250000)):
            storage = item.preview.storage
            self.assertLessEqual(storage.size(name), limit)
            with storage.open(name) as file, Image.open(file) as image:
                self.assertEqual(image.n_frames, 2)
                self.assertEqual(image.info["duration"], 120)
        for agent in ("TelegramBot", "Discordbot", "Twitterbot", "VKShare",
                      "WhatsApp"):
            page = self.client.get(
                reverse("detail", args=[item.pk]), HTTP_USER_AGENT=agent,
            )
            head = page.content.decode().split("</head>")[0]
            self.assertIn(
                f'og:image" content="https://example.test/media/{jpg}"',
                head,
            )
            self.assertLess(head.index(jpg), head.index(gif))
            self.assertIn("User-Agent", page["Vary"])
            self.assertIn("og_author", head)
            self.assertIn("Лайков - 0", head)
            self.assertContains(page, "Поделиться")

    def test_stickers(self):
        item = self.make_preview()
        other = User.objects.create_user("other")
        item.likes.create(user=other)
        url = reverse("stickers")
        self.assertEqual(self.client.get(url, {"group": "mine"}).status_code,
                         403)
        response = self.client.get(url, {"ids": f"x,{item.pk},999999"})
        rows = response.json()["items"]
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["src"].endswith(paths(item)[2]))
        self.client.force_login(other)
        for group, expected in (("mine", []), ("liked", rows)):
            result = self.client.get(url, {"group": group})
            self.assertEqual(result.json()["items"], expected)

    def test_favorite_stickers(self):
        url = reverse("stickers")
        params = {"group": "favorites"}
        self.assertEqual(self.client.get(url, params).status_code, 403)
        viewer = User.objects.create_user("viewer")
        self.client.force_login(viewer)
        items = [
            Cartoon.objects.create(
                title=str(i), author=self.author, preview=f"{i}.gif",
            )
            for i in range(26)
        ]
        for item in reversed(items[:25]):
            item.favorited_by.create(user=viewer)
        for item in items:
            item.favorited_by.create(user=self.author)
        empty = Cartoon.objects.create(title="Empty", author=self.author)
        empty.favorited_by.create(user=viewer)
        rows = self.client.get(url, params).json()["items"]
        self.assertEqual(
            [row["id"] for row in rows], [c.pk for c in items[:24]],
        )
        params["before"] = rows[-1]["cursor"]
        more = self.client.get(url, params).json()["items"]
        self.assertEqual([row["id"] for row in more], [items[24].pk])

    def test_studio_stickers(self):
        url = reverse("stickers")
        self.client.force_login(self.author)
        team = Studio.objects.create(name="Team")
        seat = team.seat_set.create(user=self.author)
        other = User.objects.create_user("other")
        personal = Cartoon.objects.create(
            author=self.author, title="Personal", preview="a.gif",
        )
        first = Cartoon.objects.create(
            author=other, studio=team, title="First", preview="b.gif",
        )
        second = Cartoon.objects.create(
            author=self.author, studio=team, title="Second", preview="c.gif",
        )
        team.favorites.add(second)
        team.favorites.add(personal)

        def rows(**params):
            return self.client.get(url, params).json()["items"]

        mine = rows(group="mine")
        self.assertEqual([r["id"] for r in mine], [personal.pk])
        params = dict(group="mine", studio=team.pk)
        self.assertEqual(
            [r["id"] for r in rows(**params)], [second.pk, first.pk],
        )
        params["group"] = "favorites"
        result = rows(**params)
        self.assertEqual([r["id"] for r in result], [personal.pk, second.pk])
        self.assertEqual(
            rows(**params, before=result[0]["cursor"]), result[1:],
        )
        self.assertEqual(rows(group="favorites"), [])
        seat.delete()
        for group in ("mine", "favorites"):
            params["group"] = group
            self.assertEqual(self.client.get(url, params).status_code, 403)

    def test_cleanup_after_delete(self):
        item = self.make_preview()
        names = paths(item)
        storage = item.preview.storage
        with self.captureOnCommitCallbacks(execute=True):
            item.delete()
        self.assertFalse(any(storage.exists(name) for name in names))
