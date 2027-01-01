"""Opt-in cross-version check. Only run with trusted sibling repositories."""
import base64
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from cartoons.models import Cartoon
from cartoons.ppaaaaa_export import EXTENSIONS
from cartoons.tests.helpers import PNG_FRAME


class FormatMatrix(TestCase):
    def test_site_and_both_editor_generations(self):
        root = Path(settings.BASE_DIR)
        paths = [base / repo / "web/ppaaaaa.js"
                 for base in (root / "components", root.parent)
                 for repo in ("AnimateFX", "Panetix")]
        with TemporaryDirectory() as work, self.settings(MEDIA_ROOT=work):
            user = User.objects.create_user("matrix")
            self.client.force_login(user)
            item = Cartoon.objects.create(
                author=user, title="<b>matrix</b>", fps=12,
                frames_data=[PNG_FRAME] * 2,
                frame_backgrounds=["#000000", "#ffffff"])
            archives = {}
            for ext in EXTENSIONS:
                response = self.client.post(
                    reverse("download_cartoon", args=[item.pk]),
                    {"extension": ext})
                try:
                    self.assertEqual(response.status_code, 200)
                    archives[ext] = base64.b64encode(
                        b"".join(response.streaming_content)).decode()
                finally:
                    response.close()
            item.frame_backgrounds = ["#123456", "#ffffff"]
            item.save(update_fields=["frame_backgrounds"])
            response = self.client.post(
                reverse("download_cartoon", args=[item.pk]),
                {"extension": ".ppaaaaa"},
            )
            try:
                self.assertEqual(response.status_code, 200)
                archives["colored"] = base64.b64encode(
                    b"".join(response.streaming_content)).decode()
            finally:
                response.close()
            result = subprocess.run(
                ["node", "-e", MATRIX, *map(str, paths)],
                input=json.dumps(archives), text=True,
                capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)


MATRIX = """
const assert = require("node:assert/strict");
const codecs = process.argv.slice(1).map(path => require(path));
const files = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
const bytes = async frames => Promise.all(
    frames.map(async f => Buffer.from(await f.arrayBuffer())));
(async () => {
    const colored = new Blob([Buffer.from(files.colored, "base64")]);
    const site = [new Blob([Buffer.from(files[".ppaaaaa"], "base64")])];
    const {metadata,frames} = await codecs[0].importFile(site[0]);
    const original = await bytes(frames);
    for (const editor of [codecs[0], codecs[2]]) {
        for (const ext of editor.EXTENSIONS) {
            assert(editor.downloadName("matrix", ext).endsWith(ext));
            site.push(await editor.exportFile(metadata, frames, {
                ...metadata.editor, version: editor.FORMAT_VERSION + ".0"
            }));
        }
    }
    for (const reader of codecs) {
        for (const file of site) {
            if (reader.FORMAT_VERSION === "1.2" && file === site[2]) {
                await assert.rejects(reader.importFile(file));
                continue;
            }
            const result = await reader.importFile(file);
            assert.equal(result.metadata.format_version,
                file === site[2] ? "1.3" : "1.2");
            assert.equal(result.metadata.title, "<b>matrix</b>");
            assert.equal(result.metadata.fps, 12);
            assert.deepEqual(
                result.metadata.frame_backgrounds, ["#000000", "#ffffff"]);
            assert.deepEqual(await bytes(result.frames), original);
        }
    }
    for (const reader of codecs) {
        if (reader.FORMAT_VERSION === "1.2") {
            await assert.rejects(reader.importFile(colored));
        } else {
            const result = await reader.importFile(colored);
            assert.equal(result.metadata.format_version, "1.3");
            assert.deepEqual(result.metadata.frame_backgrounds,
                ["#123456", "#ffffff"]);
            assert.deepEqual(await bytes(result.frames), original);
        }
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
