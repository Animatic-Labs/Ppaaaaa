import json
import wave
from io import BytesIO
from zipfile import ZipFile

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from cartoons.ppaaaaa_export import write_cartoon_archive

from . import test_frame_uploads


class SoundTests(test_frame_uploads.TestCase):
    setUp = test_frame_uploads.FrameUploadTests.setUp
    publish = test_frame_uploads.FrameUploadTests.publish

    def track(self, length=1):
        output = BytesIO()
        with wave.open(output, "wb") as stream:
            stream.setparams((1, 2, 8000, 0, "NONE", ""))
            stream.writeframes(bytes(16000))
        self.raw = output.getvalue()
        self.meta = {
            "files": 1, "mode": "music",
            "clips": [{
                "at": 0, "start": 0, "length": length, "muted": False,
                "file": 0, "track": 0, "volume": 1, "fadeIn": 0, "fadeOut": 0,
            }],
        }
        return {
            "sound": json.dumps(self.meta),
            "audio": SimpleUploadedFile("test.wav", self.raw),
        }

    def test_roundtrip(self):
        reply = self.publish([0, 1, 2], **self.track())
        self.assertEqual(reply.json()["verified_frames"], 3)
        self.item.refresh_from_db()
        self.assertEqual(self.item.sound, self.meta)
        url = reverse("cartoon_frame", args=[self.item.pk])
        query = {"audio": 1, "index": 0, "version": "old"}
        self.assertEqual(self.client.get(url, query).status_code, 409)
        query["version"] = self.item.updated_at.isoformat()
        self.assertEqual(self.client.get(url, query).content, self.raw)
        with (
            write_cartoon_archive(self.item) as archive,
            ZipFile(archive) as z,
        ):
            self.assertEqual(z.read("audio/000.bin"), self.raw)
            data = json.loads(z.read("metadata.json"))
            self.assertEqual(data["format_version"], "1.1")
            self.assertEqual(data["sound"], self.meta)

    def test_overrun(self):
        self.publish([0, 1, 2], **self.track(30))
        self.item.refresh_from_db()
        self.assertIsNone(self.item.sound)
        self.assertEqual(self.item.title, "old")
