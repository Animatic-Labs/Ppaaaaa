import hashlib
from io import BytesIO

from django.conf import settings
from django.core.files.base import ContentFile
from django.db.models import F, OuterRef, Subquery
from django.http import JsonResponse
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from PIL import Image

from .models import Cartoon, Studio


def paths(cartoon):
    key = f"{cartoon.pk}/{cartoon.created_at}/{cartoon.preview.name}"
    digest = hashlib.sha256(key.encode()).hexdigest()[:32]
    return [f"social/{digest}.{ext}" for ext in ("jpg", "gif", "small.gif")]


def encode(frames, delays, limit):
    for width in (480, 320, 200, 120, 80):
        images = []
        for frame in frames:
            image = frame.copy()
            image.thumbnail((width, width))
            images.append(image.convert("P", palette=Image.Palette.ADAPTIVE,
                                        colors=64))
        output = BytesIO()
        images[0].save(
            output, "GIF", save_all=True, append_images=images[1:],
            duration=delays, loop=0,
        )
        if output.tell() <= limit:
            return output.getvalue()
    raise ValueError("Превью превышает лимит")


def build_previews(cartoon):
    storage = cartoon.preview.storage
    names = paths(cartoon)
    if all(storage.exists(name) for name in names):
        return
    frames, delays = [], []
    with storage.open(cartoon.preview.name) as source:
        with Image.open(source) as gif:
            for index in range(50):
                try:
                    gif.seek(index)
                except EOFError:
                    break
                frame = gif.convert("RGB")
                frame.thumbnail((640, 640))
                frames.append(frame)
                delays.append(max(20, gif.info.get("duration", 100)))
    cover = BytesIO()
    frames[0].save(cover, "JPEG", quality=85)
    for frame in frames:
        frame.thumbnail((480, 480))
    animation = encode(frames, delays, 1_000_000)
    for frame in frames:
        frame.thumbnail((160, 160))
    small = encode(frames, delays, 250_000)
    for name, data in zip(names, (cover.getvalue(), animation, small)):
        if not storage.exists(name):
            actual = storage.save(name, ContentFile(data))
            if actual != name:
                storage.delete(actual)


def social_context(cartoon, request):
    if not cartoon.preview:
        return {}
    storage = cartoon.preview.storage
    jpg, gif, _ = paths(cartoon)
    base = settings.SITE_URL.rstrip("/")
    images = []
    if storage.exists(jpg):
        images.append((base + storage.url(jpg), "image/jpeg"))
    if storage.exists(gif):
        images.append((base + storage.url(gif), "image/gif"))
    if not images:
        images.append((base + cartoon.preview.url, "image/gif"))
    twitter = images[0][0]
    return {"social_images": images, "twitter_image": twitter}


@require_GET
@never_cache
def stickers(request):
    items = Cartoon.objects.visible().exclude(preview="").only(
        "pk", "preview", "title", "created_at",
    )
    group = request.GET.get("group")
    order = "-pk"
    if group in ("mine", "liked", "favorites"):
        if not request.user.is_authenticated:
            return JsonResponse({}, status=403)
        studio = request.GET.get("studio")
        if studio:
            if (
                group == "liked" or not studio.isascii()
                or not studio.isdecimal() or len(studio) > 18
                or not Studio.objects.filter(
                    pk=studio, seat__user=request.user, seat__state="member",
                    muted=False, closing=None,
                ).exists()
            ):
                return JsonResponse({}, status=403)
            items = items.filter(is_draft=False)
        if group == "mine":
            if studio:
                items = items.filter(studio_id=studio)
            else:
                items = items.filter(author=request.user, studio=None)
        elif group == "liked":
            items = items.filter(likes__user=request.user)
        elif studio:
            links = Studio.favorites.through.objects.filter(
                studio_id=studio, cartoon_id=OuterRef("pk"),
            )
            items = items.annotate(
                favorite_id=Subquery(links.values("pk")[:1]),
            ).filter(favorite_id__isnull=False)
        else:
            items = items.filter(favorited_by__user=request.user).annotate(
                favorite_id=F("favorited_by__pk"),
            )
        if group == "favorites":
            order = "-favorite_id"
        before = request.GET.get("before", "")
        if before.isdecimal() and len(before) <= 18:
            if group == "favorites":
                items = items.filter(favorite_id__lt=int(before))
            else:
                items = items.filter(pk__lt=int(before))
    else:
        ids = request.GET.get("ids", "").split(",")[:24]
        items = items.filter(pk__in=[
            int(i) for i in ids if i.isdecimal() and len(i) <= 18
        ])
    rows = []
    for item in items.order_by(order)[:24]:
        small = paths(item)[2]
        storage = item.preview.storage
        rows.append({
            "id": item.pk, "title": item.title,
            "url": reverse("detail", args=[item.pk]),
            "src": storage.url(small) if storage.exists(small)
            else item.preview.url,
        })
        if group == "favorites":
            rows[-1]["cursor"] = str(item.favorite_id)
    return JsonResponse({"items": rows})
