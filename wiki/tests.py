from datetime import timedelta
from io import BytesIO, StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.utils import timezone
from PIL import Image

from cartoons.models import Comment
from .models import Bookmark, Page, Picture, Revision
from .services import Conflict, submit
from .rendering import compare


@override_settings(RATE_LIMIT_ENABLED=False)
class WikiTests(TestCase):
    def setUp(self):
        def user(name, staff=False):
            return get_user_model().objects.create_user(
                name,
                is_staff=staff,
                date_joined=timezone.now() - timedelta(days=2),
            )

        self.user = user("Kirill")
        self.staff = user("Luna", True)
        self.other = user("Fox")
        self.client.force_login(self.user)
        self.url = "/wiki/Ёжик"
        self.new = "/wiki/special/create"

    def create(self):
        res = self.client.post(
            self.new, {"action": "save", "text": "Текст", "title": "Ёжик"}
        )
        self.assertEqual(res.status_code, 302, res.content)

    def send(self, op, base, parent, text="Новое", **extra):
        return self.client.post(
            self.url + ("/edit" if op == "save" else "/manage"),
            dict(action=op, base=base, parent=parent, text=text, **extra),
        )

    def verify(self):
        self.create()
        self.client.force_login(self.staff)
        self.assertEqual(self.send("verify", "0.1", "0.1").status_code, 302)
        self.client.force_login(self.user)

    def test_home(self):
        self.assertEqual(Client().get("/wiki").status_code, 200)
        data = {"action": "save", "text": "## Любая страница"}
        self.assertEqual(
            self.client.post("/wiki/edit", data).status_code, 403
        )
        self.client.force_login(self.staff)
        self.assertEqual(
            self.client.post("/wiki/edit", data).status_code, 302
        )
        self.assertContains(Client().get("/wiki"), "Любая страница")
        for a in ["history", "pending", "edit", "revision/1.0", "diff/1.0"]:
            self.assertEqual(self.client.get("/wiki/" + a).status_code, 200)
        self.assertEqual(
            self.client.post("/wiki/edit", data).status_code, 404
        )

    def test_age_names_and_open(self):
        for title in (
            "EDIT",
            "history",
            "revision",
            "diff",
            "pending",
            "special",
            "../x",
        ):
            self.assertEqual(
                self.client.post(
                    self.new,
                    {"title": title, "action": "save", "text": "test"},
                ).status_code,
                409,
            )
        self.user.date_joined = timezone.now()
        self.user.save()
        self.assertEqual(self.client.get(self.new).status_code, 403)
        self.client.force_login(self.other)
        self.create()
        self.assertContains(Client().get(self.url), "ещё не проверена")
        self.assertEqual(self.send("save", "0.1", "0.1").status_code, 302)
        self.assertEqual(self.send("save", "0.1", "0.1").status_code, 409)
        self.assertContains(Client().get(self.url), "0.2")
        self.assertEqual(self.client.get("/wiki/ёжик").status_code, 302)

    def test_review(self):
        self.verify()
        for parent, text in (
            ("1.0", "Красный мяч"),
            ("1.0", "Синий мяч"),
            ("1.1", "Большой мяч"),
        ):
            self.assertEqual(
                self.send("save", "1.0", parent, text).status_code, 302
            )
        self.assertContains(self.client.get(self.url + "/edit"), "1.3")
        self.assertEqual(self.send("accept", "1.0", "1.3").status_code, 403)
        self.assertNotContains(Client().get(self.url), "мяч")
        self.assertEqual(
            Client().get(self.url + "/revision/1.3").status_code, 404
        )
        self.client.force_login(self.staff)
        self.assertEqual(
            self.send(
                "reject", "1.0", "1.2", reason="Уточнить"
            ).status_code,
            302,
        )
        self.assertEqual(self.send("accept", "1.0", "1.3").status_code, 302)
        self.assertEqual(self.send("accept", "1.0", "1.1").status_code, 409)
        self.assertEqual(
            Revision.objects.get(major=1, minor=1).state, "stale"
        )
        self.assertContains(Client().get(self.url), "Большой мяч")
        self.assertContains(
            self.client.get(self.url + "/diff/2.0/1.0"), "<ins>"
        )
        self.client.force_login(self.other)
        self.assertEqual(
            self.client.get(self.url + "/revision/1.2").status_code, 404
        )
        self.client.force_login(self.user)
        self.assertContains(
            self.client.get("/wiki/special/mine"), "Уточнить"
        )

    def test_images(self):
        self.verify()

        def upload(data):
            return self.client.post(
                "/wiki/special/upload",
                {"image": SimpleUploadedFile("test.png", data)},
            )

        self.assertEqual(upload(b"fake").status_code, 400)
        buf = BytesIO()
        Image.new("RGB", (24, 24)).save(buf, "PNG")
        pk = upload(buf.getvalue()).json()["id"]
        url = f"/wiki/special/files/{pk}"
        self.assertEqual(Client().get(url).status_code, 404)
        text = f"![Кадр](wiki-file:{pk})"
        self.assertEqual(
            self.send("save", "1.0", "1.0", text).status_code, 302
        )
        self.assertEqual(Client().get(url).status_code, 404)
        self.client.force_login(self.staff)
        self.send("accept", "1.0", "1.1")
        self.assertContains(Client().get(self.url), url)
        self.assertEqual(Client().get(url)["Content-Type"], "image/webp")

    def test_render(self):
        self.create()
        text = """@Luna [[Ёжик|Домой]] **текст** <script>bad()</script>

:::cartoons 1 2
:::

`@Luna`

{% debug %} [x](javascript:alert(1))"""
        self.send("save", "0.1", "0.1", text)
        res = Client().get(self.url)
        self.assertContains(res, "<strong>текст</strong>")
        self.assertContains(res, "/user/Luna/")
        self.assertContains(res, "Домой</a>")
        self.assertContains(res, "<code>@Luna</code>")
        self.assertNotContains(res, "<script>bad()")
        self.assertNotContains(res, 'href="javascript:')
        self.assertContains(res, "{% debug %}")
        self.assertIn("<del>мяч</del>", compare("Мой мяч", "Мой дом")[0])

    def test_latest_comment(self):
        self.create()
        page = Page.objects.get()
        row = Comment.objects.create(
            page=page.topic, author=self.user, text="Привет",
        )
        url = self.client.get("/").context["latest_comments"][0]["url"]
        self.assertEqual(url, f"{page.url()}?comment={row.pk}")
        self.assertContains(self.client.get(url), f"focusComment: {row.pk},")
        page.deleted = True
        page.save()
        self.assertFalse(self.client.get("/").context["latest_comments"])

    def test_social(self):
        self.create()
        for a in ["favorite", "watch"]:
            self.send(a, "", "")
        self.assertTrue(Bookmark.objects.get().favorite)
        pk = Page.objects.get().pk
        path = f"/wiki/special/comments/{pk}"
        res = self.client.post(
            path + "/add",
            {"text": "@Luna Привет"},
            content_type="application/json",
        )
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(Comment.objects.get().page, f"wiki:{pk}")
        self.assertEqual(self.client.get(path).status_code, 200)
        self.client.force_login(self.staff)
        self.send("verify", "0.1", "0.1")
        self.send("rename", "", "", title="Новый ёж")
        self.assertEqual(Client().get(self.url).status_code, 302)
        self.url = "/wiki/Новый_ёж"
        self.client.force_login(self.user)
        self.assertContains(
            self.client.get("/wiki/special/watch"), "Изменения с"
        )
        self.assertContains(self.client.get(self.url), "Новый ёж")
        self.assertContains(
            self.client.get("/wiki/special/watch"), "Прочитано"
        )
        self.assertEqual(self.client.get(path).status_code, 200)
        for k in ("favorites", "pages", "log", "search", "changes"):
            self.assertEqual(
                self.client.get("/wiki/special/" + k).status_code, 200
            )
        self.client.force_login(self.staff)
        self.send("delete", "", "")
        self.assertEqual(Client().get(self.url).status_code, 404)
        self.send("restore", "", "")
        self.assertEqual(Client().get(self.url).status_code, 200)

    def test_staff_revision_and_rollback(self):
        self.verify()
        self.send("save", "1.0", "1.0")
        self.client.force_login(self.staff)
        self.assertContains(self.client.get("/wiki/special/queue"), "1.1")
        self.send("review", "1.0", "1.1", "Исправлено")
        live = Page.objects.get().live
        self.assertEqual(live.parent.author, self.user)
        self.assertEqual(live.author, self.staff)
        self.assertEqual(live.parent.state, "approved")
        self.send("rollback", "2.0", "1.0")
        self.assertEqual(str(Page.objects.get().live), "3.0")
        self.send("hide", "3.0", "2.0")
        self.assertEqual(
            Client().get(self.url + "/revision/2.0").status_code, 404
        )
        self.assertNotContains(
            Client().get(self.url + "/diff/3.0"), "Исправлено"
        )

    def test_parallel_snapshots_and_csrf(self):
        self.verify()
        stale = Page.objects.get()
        self.send("save", "1.0", "1.0", "Первый текст")
        with self.assertRaises(Conflict):
            submit(
                self.other,
                stale,
                "save",
                {
                    "base": "1.0",
                    "parent": "1.0",
                    "text": "Второй",
                },
            )
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.staff)
        response = protected.post(
            self.url + "/manage",
            {
                "action": "accept",
                "base": "1.0",
                "parent": "1.1",
            },
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(str(Page.objects.get().live), "1.0")

    def test_cleanup(self):
        self.create()
        unused = Picture.objects.create(owner=self.user, data=b"x")
        used = Picture.objects.create(owner=self.user, data=b"y")
        used.revisions.add(Page.objects.get().live)
        Picture.objects.update(created=timezone.now() - timedelta(days=31))
        call_command("cleanup_wiki_images", stdout=StringIO())
        self.assertTrue(Picture.objects.filter(pk=unused.pk).exists())
        call_command("cleanup_wiki_images", apply=True, stdout=StringIO())
        self.assertEqual(Picture.objects.get(), used)
