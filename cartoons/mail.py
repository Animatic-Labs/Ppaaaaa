from datetime import timedelta
from io import BytesIO

from django import forms
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import (
    Case, Count, Exists, F, Max, Prefetch, Q, Subquery, When,
)
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods
from PIL import Image, ImageOps

from .models import Cartoon, Letter, MailIgnore, MailTyping, Mute
from .ratelimit import hit


def admins():
    return User.objects.filter(is_active=True, is_superuser=True)


def ignored(user):
    return MailIgnore.objects.filter(owner=user).values("peer_id")


def incoming(user):
    rows = Letter.objects.filter(recipient=user)
    if not user.is_superuser:
        rows = rows.exclude(sender=None)
    return rows.exclude(sender_id__in=ignored(user))


def number(value):
    if not value.isascii() or not value.isdecimal() or len(value) > 18:
        raise Http404
    return int(value)


class GuestForm(forms.Form):
    email = forms.EmailField(required=False, label="Почта", max_length=254)
    body = forms.CharField(
        widget=forms.Textarea, max_length=4000, label="Обращение"
    )


class Compose(forms.Form):
    body = forms.CharField(required=False, max_length=4000)
    cartoon = forms.IntegerField(
        required=False, min_value=1, max_value=2**63 - 1
    )
    picture = forms.FileField(required=False)

    def clean_cartoon(self):
        pk = self.cleaned_data["cartoon"]
        if pk is not None:
            try:
                return Cartoon.objects.visible().get(pk=pk)
            except Cartoon.DoesNotExist:
                raise forms.ValidationError("Мульт недоступен.")

    def clean_picture(self):
        upload = self.cleaned_data["picture"]
        if not upload:
            return None
        error = forms.ValidationError("Нужен PNG или JPEG до 5 МБ и 12 Мп.")
        if upload.size > 5 * 1024**2:
            raise error
        try:
            with Image.open(upload, formats=["PNG", "JPEG"]) as image:
                if image.width * image.height > 12000000:
                    raise error
                image.thumbnail((1920, 1920))
                output = BytesIO()
                clean = ImageOps.exif_transpose(image).convert("RGBA")
                clean.info.clear()
                clean.save(output, "WEBP", quality=85)
                return output.getvalue()
        except (
            OSError,
            ValueError,
            SyntaxError,
            Image.DecompressionBombError,
        ):
            raise error

    def clean(self):
        data = super().clean()
        if not any(data.values()):
            raise forms.ValidationError(
                "Добавьте текст, картинку или мульт."
            )
        return data


@never_cache
@require_http_methods(["GET", "POST"])
def contact(request):
    if request.user.is_authenticated:
        targets = list(admins().exclude(pk=request.user.pk)[:2])
        key = str(targets[0].pk) if len(targets) == 1 else "support"
        return redirect(reverse("mail") + "?peer=" + key)
    form = GuestForm(request.POST if request.method == "POST" else None)
    if form.is_valid():
        error = hit(request, "appeal")
        if error:
            form.add_error(None, error)
        else:
            email = form.cleaned_data["email"] or "не указана"
            body = "Почта: " + email + "\n" + form.cleaned_data["body"]
            if Letter.objects.bulk_create(
                [Letter(recipient=u, body=body) for u in admins()]
            ):
                return redirect(reverse("contact") + "?sent")
            form.add_error(None, "Сейчас нет доступных администраторов.")
    return render(request, "cartoons/contact.html", {"form": form})


@never_cache
@login_required
@require_GET
def find(request):
    query = request.GET.get("q", "").strip()[:100]
    if not query:
        return JsonResponse({"items": []})
    if "cartoon" in request.GET:
        rows = Cartoon.objects.discoverable().filter(
            title__icontains=query)
        items = rows.order_by("-pk").values_list("pk", "title")
    else:
        rows = User.objects.filter(
            is_active=True, username__icontains=query
        )
        items = (
            rows.exclude(pk=request.user.pk)
            .order_by("username")
            .values_list("pk", "username")
        )
    return JsonResponse({"items": list(items[:12])})


@never_cache
@login_required
@require_GET
def picture(request, pk):
    user = request.user
    access = Q(sender=user) | Q(pk__in=incoming(user).values("pk"))
    if user.is_superuser:
        access |= Q(letter__recipient=user, letter__sender=None)
    row = get_object_or_404(
        Letter.objects.filter(access, picture__isnull=False).distinct(),
        pk=number(pk),
    )
    return HttpResponse(bytes(row.picture), content_type="image/webp")


def dialogs(user):
    rows = incoming(user) | Letter.objects.filter(sender=user).exclude(
        recipient_id__in=ignored(user)
    )
    groups = (
        rows.annotate(
            partner=Case(
                When(sender=user, then=F("recipient_id")),
                default=F("sender_id"),
            )
        )
        .values("partner")
        .annotate(
            last=Max("pk"),
            count=Count("pk", filter=Q(recipient=user, read=False)),
        )
        .order_by("-last")
    )
    people = User.objects.select_related("preference").in_bulk(
        g["partner"] for g in groups if g["partner"]
    )
    for group in groups:
        group["person"] = people.get(group["partner"])
    return groups


def history(rows):
    return (
        rows.defer("picture")
        .annotate(
            attached=Case(
                When(picture__isnull=False, then=True), default=False
            )
        )
        .select_related("sender__preference", "cartoon")
    )


@transaction.atomic
def report(user, peer, rows):
    evidence = list(rows.order_by("-id").only("id")[:10])
    if not evidence or not rows.filter(sender=peer).exists():
        return "Нет входящих сообщений."
    targets = list(admins())
    if not targets:
        return "Сейчас нет доступных администраторов."
    for admin in targets:
        item = Letter.objects.create(
            recipient=admin,
            body=f"Жалоба на спам от @{user.username} на @{peer.username}",
        )
        item.evidence.add(*evidence)


def action(request, peer, support, rows, blocked):
    user = request.user
    op = request.POST.get("action")
    if op == "read":
        through = number(request.POST.get("through", ""))
        rows.filter(recipient=user, read=False, pk__lte=through).update(
            read=True
        )
        return None
    if not peer and not support:
        raise Http404
    if peer and op in ("ignore", "restore"):
        if op == "ignore":
            MailIgnore.objects.get_or_create(owner=user, peer=peer)
        else:
            blocked.delete()
        return None
    if peer and op == "report":
        return hit(request, "appeal") or report(user, peer, rows)
    if op != "send":
        raise Http404
    if (
        peer
        and not peer.is_superuser
        and Mute.active().filter(user=user).exists()
    ):
        return "Во время мута можно писать только администрации."
    targets = list(admins().exclude(pk=user.pk)) if support else [peer]
    if not targets or not all(u.is_active for u in targets):
        return "Нет доступных получателей."
    error = hit(request, "appeal" if support else "mail")
    if not error and request.FILES:
        error = hit(request, "mail_picture")
    if error:
        return error
    form = Compose(request.POST, request.FILES)
    if not form.is_valid():
        return " ".join(
            msg for errors in form.errors.values() for msg in errors
        )
    Letter.objects.bulk_create(
        [
            Letter(sender=user, recipient=u, **form.cleaned_data)
            for u in targets
        ]
    )

    if peer:
        MailTyping.objects.filter(sender=user, recipient=peer).delete()


def typing(request, peer):
    user = request.user
    state = MailTyping.objects.filter(sender=user, recipient=peer)
    if request.POST.get("active") != "1":
        state.delete()
    elif (
        peer.is_active
        and (peer.is_superuser or not Mute.active().filter(user=user).exists())
        and not MailIgnore.objects.filter(owner=peer, peer=user).exists()
    ):
        now = timezone.now()
        if not state.filter(until__gt=now + timedelta(seconds=2)).exists():
            MailTyping.objects.update_or_create(
                sender=user,
                defaults={
                    "recipient": peer,
                    "until": now + timedelta(seconds=3),
                },
            )
    return HttpResponse(status=204)


def poll_peer(user, peer_id, after, paused):
    # Each direction can use the (sender, recipient, id) index.
    letters = Letter.objects.filter(pk__gt=after)
    peers = User.objects.exclude(pk=user.pk).annotate(
        hidden_dialog=Exists(
            MailIgnore.objects.filter(owner=user, peer_id=peer_id)
        ),
        typing_until=Subquery(
            MailTyping.objects.filter(
                sender_id=peer_id, recipient=user
            ).values("until")[:1]
        ),
    )
    if not paused:
        peers = peers.annotate(
            has_mail=Exists(letters.filter(sender=user, recipient_id=peer_id))
            | Exists(letters.filter(sender_id=peer_id, recipient=user))
        )
    return get_object_or_404(peers, pk=peer_id)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def mailbox(request):
    from . import studio_mail

    if getattr(request, "studio", None) and "room" not in request.GET:
        studio = request.studio
        if not studio.can_mail:
            return render(request, "cartoons/studio_denied.html")
        if "studio" not in request.GET:
            if request.method != "GET":
                raise Http404
            return redirect(reverse("mail")+f"?studio={studio.pk}&member=")
        if (request.GET.get("studio") != str(studio.pk)
                or "member" not in request.GET):
            return render(request, "cartoons/studio_denied.html")
    if "room" in request.GET or "studio" in request.GET:
        return studio_mail.conversation(request)
    user = request.user
    key = request.GET.get("peer", "")
    support = key == "support"
    peer = rows = blocked = None
    before = request.GET.get("before")
    after = request.GET.get("after")
    partial = "partial" in request.GET and request.method == "GET"
    delta = partial and after is not None and not before
    paused = "paused" in request.GET
    remaining = 0
    if key == "guests" and user.is_superuser:
        rows = incoming(user).filter(sender=None)
    elif key and not support:
        peer_id = number(key)
        if delta:
            peer = poll_peer(user, peer_id, number(after), paused)
            blocked = peer.hidden_dialog
            if peer.typing_until and not blocked:
                duration = peer.typing_until - timezone.now()
                remaining = max(0, int(duration.total_seconds() * 1000))
        else:
            peer = get_object_or_404(
                User.objects.exclude(pk=user.pk), pk=peer_id
            )
            blocked = MailIgnore.objects.filter(owner=user, peer=peer)
        rows = Letter.objects.filter(
            Q(sender=user, recipient=peer) | Q(sender=peer, recipient=user)
        )
    error = None
    if request.method == "POST":
        op = request.POST.get("action")
        if not key or (support and op != "send"):
            raise Http404
        if blocked and op != "restore":
            raise Http404
        if op == "typing" and peer:
            return typing(request, peer)
        error = action(request, peer, support, rows, blocked)
        if not error:
            if op == "read" and "auto" in request.POST:
                return HttpResponse(status=204)
            if op in ("ignore", "restore") or support:
                return redirect("mail")
            return redirect(
                reverse("mail") + "?peer=" + key + "&done=" + op
            )
    items = []
    first = None
    forward = False
    older = newer = False
    if rows is not None and not blocked:
        if before:
            rows = rows.filter(pk__lt=number(before))
        elif delta:
            rows = rows.filter(pk__gt=number(after))
            if paused or (peer and not peer.has_mail):
                rows = rows.none()
        else:
            first = rows.filter(recipient=user, read=False).order_by(
                "pk"
            ).values_list("pk", flat=True).first()
            if first and rows.filter(pk__gte=first).order_by(
                "pk"
            )[30:31].exists():
                forward = True
                older = rows.filter(pk__lt=first).exists()
                rows = rows.filter(pk__gte=first)
        rows = history(rows).prefetch_related(
            Prefetch(
                "evidence",
                queryset=history(Letter.objects.all()).order_by("id"),
            )
        )
        forward = delta or forward
        items = list(rows.order_by("id" if forward else "-id")[:31])
        if forward:
            newer = len(items) > 30
            items = items[:30]
        else:
            older = len(items) > 30
            items = items[:30][::-1]
    from .views import _get_user_avatar_url

    sidebar = not partial or (
        not before and (not delta or items or "sidebar" in request.GET)
    )
    if delta and not sidebar and not items and "poll" in request.GET:
        return JsonResponse({
            "owner": str(user.pk),
            "typing": remaining,
            "compose": bool(peer and not blocked),
        })
    fallback = _get_user_avatar_url(None)
    chats = dialogs(user) if sidebar else []
    for chat in chats:
        chat["avatar"] = _get_user_avatar_url(chat["person"], fallback)
    for item in items:
        for letter in [item, *item.evidence.all()]:
            letter.avatar = _get_user_avatar_url(letter.sender, fallback)
    template = "_mail_threads" if partial else "mail"
    channel = ""
    if not partial and request.session.session_key:
        channel = salted_hmac(
            "mail.poll", request.session.session_key, algorithm="sha256"
        ).hexdigest()
    age = 0
    if items:
        age = max(0, int((timezone.now() - items[-1].created).total_seconds()))

    return render(
        request,
        "cartoons/" + template + ".html",
        {
            "dialogs": chats,
            **(studio_mail.sidebar(user) if sidebar else {}),
            "channel": channel,
            "age": age,
            "sidebar": sidebar,
            "first": first or "",
            "remaining": remaining,
            "newer": newer,
            "site_url": settings.SITE_URL,
            "peer_avatar": _get_user_avatar_url(peer, fallback),
            "peer": peer,
            "key": key,
            "support": support,
            "blocked": blocked,
            "error": error,
            "ignored": User.objects.filter(pk__in=ignored(user)),
            "items": items,
            "older": older,
            "latest": items[-1].pk if items else 0,
        },
    )
