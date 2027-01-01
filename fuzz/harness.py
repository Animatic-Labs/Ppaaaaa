"""Общая настройка Django и входные данные для фаззинг-целей."""
import base64
import os
import sys
import wave
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "Ppaaaaa.settings")

FRAME_PREFIX = "data:image/png;base64,"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
PNG_URL = FRAME_PREFIX + base64.b64encode(PNG).decode("ascii")


def png_url(data):
    return FRAME_PREFIX + base64.b64encode(data).decode("ascii")


def wav():
    """Тихая моно-дорожка на 0.1 с, которую разбирает mutagen."""
    out = BytesIO()
    with wave.open(out, "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(8000)
        stream.writeframes(b"\0\0" * 800)
    return out.getvalue()


WAV = wav()
LAYERS = {
    "stack": [{
        "name": "Ink", "visible": True, "locked": False,
        "opacity": 100, "blend": "source-over",
    }],
    "rows": [[PNG_URL]],
}
SOUND = {
    "mode": "music", "files": 1,
    "clips": [{
        "track": 0, "file": 0, "at": 0, "start": 0,
        "length": 0.05, "volume": 1.0, "muted": False,
        "fadeIn": 0, "fadeOut": 0,
    }],
}


class Upload:
    def __init__(self, data):
        self.data = data
        self.size = len(data)

    def read(self):
        return self.data


class Files:
    def __init__(self, mapping):
        self.mapping = mapping

    def get(self, key):
        return self.mapping.get(key)

    def getlist(self, key):
        return list(self.mapping.get(key, ()))


class Request:
    """Минимальная замена django.http.HttpRequest для этих функций."""

    def __init__(self, post, files):
        self.POST = post
        self.FILES = Files(files)


def setup():
    import django
    django.setup()
