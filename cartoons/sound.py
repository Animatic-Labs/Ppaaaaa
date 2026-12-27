"""Private binary storage. Audio is never served as active content."""
import json
from io import BytesIO

import mutagen
from django.http import Http404, HttpResponse
from mutagen.mp3 import MP3
from mutagen.mp4 import MP4
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis
from mutagen.wave import WAVE

from .models import SoundFile


def require(condition):
    if not condition:
        raise ValueError("Invalid soundtrack")


def number(value, maximum):
    require(type(value) in (float, int) and 0 <= value <= maximum)
    return value


def duration(data):
    try:
        audio = mutagen.File(
            BytesIO(data), options=[MP3, MP4, OggOpus, OggVorbis, WAVE],
        )
        require(audio is not None and audio.info.channels in (1, 2))
        return number(audio.info.length, 900)
    except Exception as error:
        raise ValueError("Invalid audio") from error


def read_upload(request):
    if "sound" not in request.POST:
        return None
    raw = request.POST["sound"]
    require(len(raw) <= 65536)
    try:
        meta = json.loads(raw)
    except RecursionError as error:
        raise ValueError from error
    uploads = request.FILES.getlist("audio")
    if meta is None and not uploads:
        return None, []
    require(isinstance(meta, dict) and set(meta) == {"mode", "files", "clips"})
    require(meta["mode"] in ("loop", "music", "once"))
    require(type(meta["files"]) is int)
    require(1 <= len(uploads) == meta["files"] <= 128)
    require(sum(f.size for f in uploads) <= 64 * 1024 ** 2)
    files = [f.read() for f in uploads]
    lengths = [duration(data) for data in files]
    require(sum(lengths) <= 900)
    clips = meta["clips"]
    require(isinstance(clips, list) and 1 <= len(clips) <= 128)
    keys = {
        "track", "file", "at", "start", "length", "volume", "muted",
        "fadeIn", "fadeOut",
    }
    total = 0
    used = set()
    for clip in clips:
        require(isinstance(clip, dict) and set(clip) == keys)
        index = clip["file"]
        require(type(index) is int and 0 <= index < len(files))
        used.add(index)
        track = clip["track"]
        require(type(track) is int and 0 <= track < 16)
        require(type(clip["muted"]) is bool)
        number(clip["volume"], 2)
        number(clip["at"], 900)
        length = number(clip["length"], 900)
        require(length >= .001)
        total += length
        require(number(clip["start"], 900) + length <= lengths[index] + .05)
        fade = number(clip["fadeIn"], length)
        require(fade + number(clip["fadeOut"], length) <= length)
    require(total <= 900.00001 and len(used) == len(files))
    return meta, files


def store(cartoon, files):
    cartoon.audio_files.all().delete()
    for index, data in enumerate(files):
        cartoon.audio_files.create(position=index, data=data)


def response(allowed, index, version):
    item = SoundFile.objects.filter(
        cartoon__in=allowed, position=index,
    ).values_list("cartoon__updated_at", "data").first()
    if not item:
        raise Http404
    if item[0].isoformat() != version:
        return HttpResponse(status=409)
    result = HttpResponse(
        bytes(item[1]), content_type="application/octet-stream",
    )
    result["Content-Disposition"] = "attachment"
    result["X-Content-Type-Options"] = "nosniff"
    return result
