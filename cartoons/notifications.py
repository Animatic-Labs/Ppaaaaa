from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.http import HttpResponse, JsonResponse
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .models import Notification


def studio_notice(studio_id, kind, actor=None, **fields):
    rows = Notification.objects.filter(studio_id=studio_id)
    rows.create(studio_id=studio_id, kind=kind, actor=actor, **fields)
    for pk in rows.order_by("-pk").values_list("pk", flat=True)[100:101]:
        rows.filter(pk__lte=pk).delete()


def notify(owner_id, kind, actor=None, **fields):
    cartoon = fields.get("cartoon")
    if cartoon and cartoon.studio_id and kind in ("comment", "medal"):
        studio_notice(cartoon.studio_id, kind, actor, **fields)
        return
    # Callers run inside the event transaction.
    if not owner_id or (actor and actor.pk == owner_id):
        return
    User.objects.select_for_update().only("id").get(pk=owner_id)
    rows = Notification.objects.filter(owner_id=owner_id)
    rows.create(owner_id=owner_id, kind=kind, actor=actor, **fields)
    cutoff = rows.order_by("-id").values_list("id", flat=True)[100:101]
    for pk in cutoff:
        rows.filter(pk__lte=pk).delete()


def serialize(row, fallback):
    from .templatetags.cartoon_tags import display_name

    item = {
        "id": str(row.pk), "read": row.read, "created": row.created,
        "kind": row.kind, "text": row.message, "until": row.until,
    }
    if row.kind == "mute":
        return item
    actor = row.actor
    avatar = getattr(getattr(actor, "preference", None), "avatar_gif", None)
    item["avatar"] = avatar.url if avatar else fallback
    item["name"] = display_name(actor) or "Удалённый пользователь"
    studio = None
    if row.kind == "publish" and row.cartoon_id:
        studio = row.cartoon.studio
    if row.kind == "comment" and row.comment_id:
        studio = row.comment.studio
    if studio:
        item["name"] = studio.name
        item["avatar"] = studio.avatar_url
    if row.kind == "studio":
        item["url"] = reverse("studios")
        if row.studio_event_id:
            event = row.studio_event
            s = event.studio
            item.update(name=s.name, avatar=s.avatar_url)
            if event.kind in ("incoming", "outgoing"):
                suffix = (f"&member={event.peer_id}"
                          if event.kind == "incoming" else "")
                item["url"] = reverse("mail") + f"?studio={s.pk}{suffix}"
            else:
                item["url"] = reverse("studio", args=[s.pk]) + "?tab=polls"
    elif row.kind == "follow":
        item["url"] = (
            reverse("user_profile", args=[actor.username]) if actor else "/"
        )
    elif row.kind == "publish":
        item["url"] = reverse("detail", args=[row.cartoon_id])
        item["text"] = row.cartoon.title
    elif row.kind == "gift":
        item["url"] = reverse("wallet")
    else:
        url = reverse("detail", args=[row.cartoon_id])
        if row.comment_id:
            item["url"] = f"{url}?comment={row.comment_id}"
            item["text"] = (
                "Комментарий удалён" if row.comment.is_deleted
                else row.comment.text[:240]
            )
        else:
            item["url"] = url + "#medals"
            item["text"] = row.cartoon.title
    return item


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def inbox(request):
    from .views import _get_user_avatar_url

    studio = request.studio
    if studio and not studio.can_mail:
        return JsonResponse(dict(
            denied=True, items=[], letters=0, count=0, unread=False,
        ))
    rows = (Notification.objects.filter(studio=studio) if studio else
            Notification.objects.filter(owner=request.user))
    if request.method == "POST":
        key = request.POST.get("id", "")
        if key != "all":
            if not (key.isascii() and key.isdecimal() and len(key) <= 18):
                return HttpResponse(status=400)
            rows = rows.filter(pk=int(key))
        rows.filter(read=False).update(read=True)
        return HttpResponse(status=204)
    from .mail import incoming

    from .studio_mail import unread_count
    letters = unread_count(request.user, studio)
    if not studio:
        letters += incoming(request.user).filter(read=False).count()
    unread = rows.filter(read=False).count()
    counts = {
        "unread": bool(unread),
        "count": unread,
        "letters": letters,
    }
    if "status" in request.GET:
        return JsonResponse(counts)
    fallback = _get_user_avatar_url(None)
    rows = rows.select_related(
        "actor__preference", "cartoon", "comment",
    ).order_by("-id")[:100]
    counts["items"] = [serialize(r, fallback) for r in rows]
    return JsonResponse(counts)
