import json
from zipfile import ZipFile

from django.core.files.uploadedfile import SimpleUploadedFile

from cartoons.ppaaaaa_export import write_cartoon_archive

from . import test_frame_uploads as uploads


class LayerTests(uploads.TestCase):
    setUp = uploads.FrameUploadTests.setUp
    publish = uploads.FrameUploadTests.publish

    def send_layers(self, count=2):
        layer = {
            "name": "Слой", "visible": True, "locked": False,
            "opacity": 80, "blend": "multiply",
        }
        self.layers = {
            "stack": [layer] * count,
            "rows": [[frame, None] for frame in self.item.frames_data],
        }
        file = SimpleUploadedFile(
            "layers.json", json.dumps(self.layers).encode(),
        )
        return self.publish([0, 1, 2], layers=file)

    def test_roundtrip(self):
        self.assertEqual(self.send_layers().json()["verified_frames"], 3)
        self.item.refresh_from_db()
        self.assertEqual(self.item.layers, self.layers)
        with (
            write_cartoon_archive(self.item) as archive,
            ZipFile(archive) as z,
        ):
            meta = json.loads(z.read("metadata.json"))
            self.assertEqual(meta["format_version"], "1.2")
            self.assertEqual(json.loads(z.read("layers.json")), self.layers)

    def test_invalid_stack(self):
        self.send_layers(17)
        self.item.refresh_from_db()
        self.assertIsNone(self.item.layers)
        self.assertEqual(self.item.title, "old")
