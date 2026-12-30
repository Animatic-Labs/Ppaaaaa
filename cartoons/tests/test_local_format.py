import base64
import json
import shutil
import subprocess
import zipfile
from io import BytesIO
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.staticfiles import finders
from django.contrib.staticfiles.views import serve
from django.test import TestCase, SimpleTestCase, RequestFactory, Client
from django.urls import reverse
from PIL import Image

from cartoons.models import Cartoon
from cartoons.ppaaaaa_export import (
    DOWNLOAD_EXTENSIONS, EXTENSIONS, ExportError, pinned_editor_version,
)
from cartoons.tests.helpers import PNG_FRAME


class ExportVersionTests(SimpleTestCase):
    def test_requires_matching_canonical_pin(self):
        with TemporaryDirectory() as root, self.settings(BASE_DIR=Path(root)):
            lock = Path(root) / "components.json"
            with self.assertRaises(ExportError):
                pinned_editor_version()
            for tag in ("v1.0.0", "v1.0.72", "v1.1.0", "v1.1.5",
                        "v1.2.0", "v1.2.72", "v2.0.0", "1.2.1",
                        "v1.2", "v1.2.01", "v1.2.9007199254740992", None):
                lock.write_text(json.dumps(
                    {"components": {"AnimateFX": {"tag": tag}}}))
                with self.subTest(tag=tag):
                    if tag in ("v1.0.0", "v1.0.72", "v1.1.0", "v1.1.5",
                               "v1.2.0", "v1.2.72"):
                        self.assertEqual(pinned_editor_version(), tag[1:])
                    else:
                        with self.assertRaises(ExportError):
                            pinned_editor_version()


class LocalFormatTests(TestCase):
    def setUp(self):
        media = TemporaryDirectory()
        self.addCleanup(media.cleanup)
        config = self.settings(MEDIA_ROOT=media.name)
        config.enable()
        self.addCleanup(config.disable)
        self.owner = User.objects.create_user('format_owner', password='x')
        self.other = User.objects.create_user('format_other', password='x')
        self.cartoon = Cartoon.objects.create(
            title='Local format', author=self.owner,
            frames_data=[PNG_FRAME], fps=12,
            tags=['test'], description='description',
            frame_backgrounds=['#000000'],
        )

    def test_guest_cannot_import_or_export(self):
        response = self.client.get(reverse('editor_create'))
        self.assertNotContains(response, 'id="import-file"')
        self.assertNotContains(response, 'id="export-file"')
        self.assertNotContains(response, 'id="file-extension"')
        self.assertContains(response, '.ppaaaaa')
        self.assertEqual(self.client.get("/panetix/").status_code, 404)
        response = self.client.get(reverse('detail', args=[self.cartoon.pk]))
        self.assertNotContains(response, 'id="download-cartoon"')

    def test_member_has_local_editor_and_embedded_player(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse('editor_create'))
        self.assertContains(response, 'id="afx-mount"')
        self.assertContains(response, '"owner": "1"')
        self.assertContains(response, 'animatefx/editor.js')
        self.assertContains(response, 'animatefx/animate-fx.js')
        self.assertNotContains(response, 'id="import-file"')
        self.assertNotContains(response, 'href="/panetix/"')
        self.assertEqual(self.client.get("/panetix/").status_code, 404)
        response = self.client.get(reverse("detail", args=[self.cartoon.pk]))
        self.assertContains(response, '<panetix-player', count=1)
        self.assertContains(response, 'panetix/player.js')
        self.assertContains(response, 'panetix/panetix-player.js')
        self.assertNotContains(response, 'id="panetix-file"')

    def test_component_templates_and_frame_access(self):
        config = {"local_px": True, "local_file": lambda path: None}
        url = reverse("detail", args=[self.cartoon.pk])
        guest = self.client.get(url, runlocal=config)
        self.assertNotContains(guest, "download-cartoon")
        self.assertContains(guest, 'slot="statistics"')
        self.assertContains(guest, 'data-width="1"')
        self.assertContains(guest, 'data-height="1"')
        self.assertContains(guest, 'data-count="1"')
        self.assertContains(guest, self.cartoon.updated_at.isoformat())
        self.client.force_login(self.owner)
        page = self.client.get(url, runlocal=config)
        self.assertContains(page, 'slot="actions"')
        self.assertContains(page, "csrfmiddlewaretoken")
        for response in (page, guest):
            self.assertContains(response, "<panetix-player", count=1)
            self.assertNotContains(response, 'id="frame-slider"')
            self.assertNotContains(response, 'id="panetix-file"')
            paths = ["panetix/" + name + ".js" for name in
                     ("ppaaaaa", "template", "player", "panetix-player")]
            paths.append("cartoons/js/panetix-adapter.js")
            positions = [response.content.index(path.encode())
                         for path in paths]
            self.assertEqual(positions, sorted(positions))
        self.cartoon.refresh_from_db()
        self.assertEqual(self.cartoon.views_count, 2)

    def test_single_frame(self):
        self.cartoon.frames_data = [PNG_FRAME] * 15
        self.cartoon.save()
        page = self.client.get(reverse("detail", args=[self.cartoon.pk]))
        self.assertNotContains(page, 'id="frames-data"')
        url = reverse("cartoon_frame", args=[self.cartoon.pk])
        self.assertContains(page, url)
        params = {"version": self.cartoon.updated_at.isoformat()}
        for index in (0, 14):
            response = self.client.get(url, dict(params, index=index))
            self.assertEqual(response["Content-Type"], "image/png")
            self.assertEqual(
                response.content, base64.b64decode(PNG_FRAME.split(",")[1]))
        for index in (-1, 15, "bad"):
            response = self.client.get(url, dict(params, index=index))
            self.assertEqual(response.status_code, 404)
        self.cartoon.refresh_from_db()
        self.assertEqual(self.cartoon.views_count, 1)
        self.cartoon.frames_data = [PNG_FRAME]
        self.cartoon.save(update_fields=["frames_data"])
        self.assertEqual(self.cartoon.frame_rows.count(), 1)
        response = self.client.get(url, dict(params, index=0))
        self.assertEqual(response.status_code, 409)

    def test_published_cartoon_download_only_author_or_superuser(self):
        url = reverse('detail', args=[self.cartoon.pk])
        endpoint = reverse('download_cartoon', args=[self.cartoon.pk])
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(url), 'id="download-cartoon"')
        # A forged user ID/role or extension cannot grant permission.
        with patch('cartoons.views.write_cartoon_gif') as writer:
            response = self.client.post(endpoint, {
                'author_id': self.owner.pk, 'is_superuser': 'true',
                'extension': '.gif',
            })
            self.assertEqual(response.status_code, 404)
            writer.assert_not_called()
        self.client.force_login(self.owner)
        response = self.client.get(url)
        self.assertContains(response, 'id="download-cartoon"')
        self.assertContains(response, f'action="{endpoint}"')
        self._assert_download(self.client.post(endpoint), '.ppaaaaa')
        admin = User.objects.create_superuser('format_admin', password='x')
        self.client.force_login(admin)
        self.assertContains(self.client.get(url), 'id="download-cartoon"')
        self._assert_gif(self.client.post(endpoint, {"extension": ".gif"}))

    def test_all_download_extensions(self):
        self.client.force_login(self.owner)
        page = self.client.get(reverse("detail", args=[self.cartoon.pk]))
        endpoint = reverse("download_cartoon", args=[self.cartoon.pk])
        self.assertEqual(EXTENSIONS, (".ppaaaaa",))
        self.assertEqual(DOWNLOAD_EXTENSIONS, (".ppaaaaa", ".gif"))
        for extension in (".2p5a", ".tpfa", ".pp5a", ".ppfa"):
            self.assertNotContains(page, f'value="{extension}"')
            rejected = self.client.post(endpoint, {"extension": extension})
            self.assertEqual(rejected.status_code, 400)
        for extension in DOWNLOAD_EXTENSIONS:
            with self.subTest(extension=extension):
                self.assertContains(
                    page,
                    f'<option value="{extension}">{extension}</option>')
                response = self.client.post(endpoint, {"extension": extension})
                if extension == ".gif":
                    self._assert_gif(response)
                else:
                    self._assert_download(response, extension)

    def _assert_gif(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/gif")
        self.assertIn(".gif", response["Content-Disposition"])
        self.assertIn("no-store", response["Cache-Control"])
        try:
            data = b"".join(response.streaming_content)
        finally:
            response.close()
        with Image.open(BytesIO(data), formats=["GIF"]) as image:
            self.assertEqual(image.info["loop"], 0)
            self.assertEqual(image.convert("RGB").getpixel((0, 0)), (0, 0, 0))

    def test_gif_keeps_backgrounds_and_timing(self):
        self.client.force_login(self.owner)
        with BytesIO() as data:
            Image.new("RGBA", (2, 1)).save(data, format="PNG")
            png = base64.b64encode(data.getvalue()).decode()
        self.cartoon.frames_data = ["data:image/png;base64," + png] * 3
        self.cartoon.frame_backgrounds = ["#000000", "#ffffff", "#ffffff"]
        self.cartoon.save()
        endpoint = reverse("download_cartoon", args=[self.cartoon.pk])
        response = self.client.post(endpoint, {"extension": ".gif"})
        try:
            data = b"".join(response.streaming_content)
        finally:
            response.close()
        with Image.open(BytesIO(data), formats=["GIF"]) as image:
            self.assertEqual(image.n_frames, 3)
            for i, delay in enumerate([80, 90, 80]):
                image.seek(i)
                self.assertEqual(image.info["duration"], delay)
                rgb = image.convert("RGB").getpixel((0, 0))
                self.assertEqual(rgb, (255 if i else 0,) * 3)

    def _assert_download(self, response, extension):
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/zip')
        self.assertIn('attachment', response['Content-Disposition'])
        self.assertIn(extension, response['Content-Disposition'])
        self.assertIn('no-store', response['Cache-Control'])
        try:
            data = b''.join(response.streaming_content)
            with zipfile.ZipFile(BytesIO(data)) as z:
                self.assertIsNone(z.testzip())
                self.assertEqual(
                    z.namelist(), ['metadata.json', 'frames/000001.png'])
                metadata = json.loads(z.read('metadata.json'))
                self.assertEqual(
                    metadata["format_version"],
                    metadata["editor"]["version"].rsplit(".", 1)[0],
                )
                lock_path = settings.BASE_DIR / "components.json"
                lock = json.loads(lock_path.read_text(encoding="utf-8"))
                self.assertEqual(
                    "v" + metadata["editor"]["version"],
                    lock["components"]["AnimateFX"]["tag"])
                self.assertEqual(metadata['title'], 'Local format')
                self.assertEqual(metadata['description'], 'description')
                self.assertEqual(metadata['fps'], 12)
                self.assertEqual(metadata['tags'], ['test'])
                self.assertEqual(metadata['frame_backgrounds'], ['#000000'])
        finally:
            response.close()

    def test_staff_without_superuser_rights_cannot_download_another_cartoon(
            self):
        self.other.is_staff = True
        self.other.save(update_fields=['is_staff'])
        self.client.force_login(self.other)
        response = self.client.post(
            reverse('download_cartoon', args=[self.cartoon.pk]))
        self.assertEqual(response.status_code, 404)

    def test_registered_users_can_download_anonymous_cartoon(self):
        self.cartoon.author = None
        self.cartoon.save(update_fields=["author"])
        url = reverse("detail", args=[self.cartoon.pk])
        endpoint = reverse("download_cartoon", args=[self.cartoon.pk])
        page = self.client.get(url)
        self.assertContains(page, 'id="download-cartoon"')
        self.assertContains(page, 'id="download-registration"')
        self.assertContains(
            page, reverse("register") + f"?download={self.cartoon.pk}"
        )
        self.assertNotContains(
            self.client.get(url), "Другие зрители не видят эту кнопку"
        )
        with (
            patch("cartoons.views.write_cartoon_archive") as archive,
            patch("cartoons.views.write_cartoon_gif") as gif,
        ):
            for extension in DOWNLOAD_EXTENSIONS:
                self.assertEqual(
                    self.client.post(endpoint, {
                        "extension": extension,
                    }).status_code, 403
                )
            archive.assert_not_called()
            gif.assert_not_called()
        self.client.force_login(self.other)
        page = self.client.get(url)
        self.assertContains(page, 'id="download-cartoon"')
        self.assertNotContains(page, 'id="download-registration"')
        self._assert_download(self.client.post(endpoint), ".ppaaaaa")
        self._assert_gif(self.client.post(endpoint, {"extension": ".gif"}))
        admin = User.objects.create_superuser("anonymous_admin", password="x")
        self.client.force_login(admin)
        self._assert_download(self.client.post(endpoint), ".ppaaaaa")

    def test_anonymous_cartoon_download_has_csrf_and_account_limit(self):
        self.cartoon.author = None
        self.cartoon.save(update_fields=["author"])
        endpoint = reverse("download_cartoon", args=[self.cartoon.pk])
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.other)
        self.assertEqual(client.post(endpoint).status_code, 403)
        self.client.force_login(self.other)
        with self.settings(RATE_LIMIT_ENABLED=True):
            for _ in range(10):
                response = self.client.post(endpoint)
                self.assertEqual(response.status_code, 200)
                response.close()
            with patch("cartoons.views.write_cartoon_archive") as writer:
                self.assertEqual(self.client.post(endpoint).status_code, 429)
                writer.assert_not_called()

    def test_download_requires_post_and_csrf(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        endpoint = reverse('download_cartoon', args=[self.cartoon.pk])
        self.assertEqual(client.get(endpoint).status_code, 405)
        self.assertEqual(client.post(endpoint).status_code, 403)
        client.get(reverse('detail', args=[self.cartoon.pk]))
        token = client.cookies['csrftoken'].value
        response = client.post(
            endpoint, {'csrfmiddlewaretoken': 'forged'})
        self.assertEqual(response.status_code, 403)
        self._assert_download(
            client.post(endpoint, {'csrfmiddlewaretoken': token}),
            '.ppaaaaa')

    def test_download_checks_limits_and_corrupt_frames(self):
        self.client.force_login(self.owner)
        endpoint = reverse('download_cartoon', args=[self.cartoon.pk])
        response = self.client.post(endpoint, {'extension': '../wrong'})
        self.assertEqual(response.status_code, 400)
        with patch(
                'cartoons.views.ratelimit.hit', return_value='Слишком часто'):
            with patch('cartoons.views.write_cartoon_archive') as writer:
                self.assertEqual(self.client.post(endpoint).status_code, 429)
                writer.assert_not_called()
        self.cartoon.frames_data = ['not png']
        self.cartoon.save(update_fields=['frames_data'])
        self.assertEqual(self.client.post(endpoint).status_code, 422)

    def test_server_archive_opens_in_both_component_codecs(self):
        node = shutil.which('node')
        if not node:
            self.skipTest(
                'Node.js is required for the component compatibility test')
        self.client.force_login(self.owner)
        self.cartoon.frames_data = [PNG_FRAME, PNG_FRAME]
        self.cartoon.frame_backgrounds = ['#000000', '#ffffff']
        self.cartoon.save(update_fields=['frames_data', 'frame_backgrounds'])
        response = self.client.post(
            reverse('download_cartoon', args=[self.cartoon.pk]))
        self.assertEqual(response.status_code, 200)
        try:
            archive = b''.join(response.streaming_content)
        finally:
            response.close()
        script = """
const assert = require('node:assert/strict');
const fs = require('node:fs');
const codec = require(process.argv[1]);
(async () => {
    const result = await codec.importFile(new Blob([fs.readFileSync(0)]));
    assert.equal(result.metadata.format_version, process.argv[2]);
    assert.equal(result.metadata.title, 'Local format');
    assert.equal(result.metadata.fps, 12);
    assert.deepEqual(
        result.metadata.frame_backgrounds, ['#000000', '#ffffff']);
    assert.equal(result.frames.length, 2);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        for component in ('animatefx', 'panetix'):
            with self.subTest(component=component):
                codec = finders.find(f'{component}/ppaaaaa.js')
                self.assertTrue(codec)
                result = subprocess.run(
                    [
                        node, "-e", script, str(Path(codec).resolve()),
                        pinned_editor_version().rsplit(".", 1)[0],
                    ],
                    input=archive, capture_output=True, timeout=30)
                self.assertEqual(
                    result.returncode, 0,
                    result.stderr.decode('utf-8', 'replace'))

    def test_unpublished_continuation_cannot_export(self):
        self.client.force_login(self.other)
        response = self.client.get(reverse('editor_create'),
                                   {'continue': self.cartoon.pk})
        self.assertContains(response, 'id="afx-mount"')
        self.assertContains(response, '"continuation": 1')
        self.assertNotContains(response, 'id="export-file"')
        self.assertNotContains(response, 'id="file-extension"')

    def test_existing_publication_api_accepts_imported_frames(self):
        self.client.force_login(self.owner)
        # A local project is converted into the existing form fields.
        response = self.client.post(reverse('editor_create'), {
            'title': 'Imported', 'description': 'Description',
            'fps': 15, 'tags': json.dumps(['local']),
            'frames': json.dumps([PNG_FRAME, PNG_FRAME]),
            'frame_backgrounds': json.dumps(['#000000', '#ffffff']),
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(response.status_code, 200)
        cartoon = Cartoon.objects.get(title='Imported')
        self.assertEqual(cartoon.frames_data, [PNG_FRAME, PNG_FRAME])
        self.assertEqual(cartoon.frame_backgrounds, ['#000000', '#ffffff'])
        self.assertEqual(cartoon.fps, 15)
        self.assertEqual(cartoon.tags, ['local'])


class ComponentAssetsTests(SimpleTestCase):
    def test_component_assets_exist(self):
        for path in ('animatefx/editor.js', 'animatefx/editor.css',
                     'panetix/player.js',
                     'panetix/player.css'):
            self.assertTrue(finders.find(path), path)

    def test_format_implementations_are_synchronized(self):
        editor = finders.find('animatefx/ppaaaaa.js')
        player = finders.find('panetix/ppaaaaa.js')
        self.assertTrue(editor and player, 'Restore both locked components')
        self.assertEqual(Path(editor).read_bytes(), Path(player).read_bytes())

    def test_components_are_served_via_url_paths(self):
        for path in ('animatefx/editor.js', 'panetix/player.js'):
            with self.subTest(path=path):
                response = serve(RequestFactory().get('/static/' + path),
                                 path, insecure=True)
                try:
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(b''.join(response.streaming_content),
                                     Path(finders.find(path)).read_bytes())
                finally:
                    response.close()
