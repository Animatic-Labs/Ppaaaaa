import re
import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core import signing
from django.db import connection, transaction
from django.db.models import F
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.http import require_POST

from .notifications import notify
from .models import Cartoon, LeafEntry
from . import ratelimit


def lock_wallet(pk):
    # SQLite ignores select_for_update. Acquire its writer lock first.
    if connection.vendor == "sqlite":
        User.objects.filter(pk=pk).update(last_login=F("last_login"))


def candidates(user):
    return User.objects.filter(is_active=True).exclude(pk=user.pk)


@login_required
@require_POST
def gift(request):
    from .leaves import transfer

    limited = ratelimit.hit(request, 'gift')
    if limited:
        messages.error(request, limited)
        return redirect("wallet")
    form = request.POST
    try:
        if "confirm" not in form:
            amount = int(form.get("amount", ""))
            note = form.get("note", "").strip()
            if not 1 <= amount < 2**63 or len(note) > 200 or "\x00" in note:
                raise ValueError
            name = form.get("recipient", "").strip()
            if "\x00" in name or len(name) > 150:
                raise ValueError
            target = candidates(request.user).get(username=name)
            data = [request.user.pk, target.pk, target.username,
                    amount, note, uuid.uuid4().hex]
            return render(request, "gift.html", {
                "target": target, "amount": amount, "note": note,
                "confirm": signing.dumps(data, salt="gift"),
            })
        sender, pk, name, amount, note, key = signing.loads(
            form["confirm"], salt="gift", max_age=900,
        )
        if sender != request.user.pk:
            raise ValueError
        with transaction.atomic():
            lock_wallet(sender)
            users = User.objects.select_for_update().filter(
                pk__in=[sender, pk], is_active=True,
            ).order_by("pk")
            people = {u.pk: u for u in users}
            source, target = people[sender], people[pk]
            if target.username != name:
                raise ValueError
            if LeafEntry.objects.filter(key="gift:" + key).exists():
                return redirect("wallet")
            if transfer(source, -amount, "gift_out", note, key="gift:" + key,
                        actor_user=target, actor=name):
                transfer(target, amount, "gift_in", note,
                         actor_user=source, actor=source.username)
                notify(
                    target.pk, "gift", source,
                    message=f"Листики +{amount}. {note}",
                )
                messages.success(request, f"Подарок для {name} отправлен.")
            else:
                messages.error(request, "Недостаточно листиков.")
    except (ValueError, KeyError, User.DoesNotExist, signing.BadSignature):
        messages.error(request, "Проверьте ник и сумму и повторите перевод.")
    return redirect("wallet")


PREVIEW = re.compile(
    r"bot\b|crawler|spider|facebookexternalhit|vkshare|whatsapp|"
    r"linkpreview|preview/|vk\.com/dev/share",
    re.I,
)


def marker(uid, day):
    digest = salted_hmac("share-marker", f"{uid}:{day}").hexdigest()
    return f"share_{digest}"


def share_url(user, pk, url):
    if not user.is_authenticated:
        return url
    from .daily_themes import day_at

    day = day_at(timezone.now()).isoformat()
    token = signing.dumps([user.pk, pk, day], salt="repost")
    return f"{url}?share={token}"


def remember_sender(request, response):
    from .daily_themes import day_at

    if request.user.is_authenticated:
        day = day_at(timezone.now()).isoformat()
        name = marker(request.user.pk, day)
        if name not in request.COOKIES:
            response.set_cookie(
                name, "1", max_age=86400, httponly=True,
                secure=request.is_secure(), samesite="Lax",
            )
    return response


@require_POST
@transaction.atomic
def confirm_share(request, pk):
    from .daily_themes import day_at
    from .leaves import transfer

    try:
        uid, item, day = signing.loads(request.POST.get("token", ""),
                                       salt="repost")
    except signing.BadSignature:
        return HttpResponseBadRequest()
    if (
        uid == request.user.pk or pk != item
        or day != day_at(timezone.now()).isoformat()
        or PREVIEW.search(request.headers.get("User-Agent", ""))
        or (request.user.is_anonymous and marker(uid, day) in request.COOKIES)
    ):
        return HttpResponse(status=204)
    limited = ratelimit.hit(request, 'share_claim')
    if limited:
        return HttpResponse(limited, status=429)
    lock_wallet(uid)
    cartoon = Cartoon.objects.filter(pk=pk).first()
    user = User.objects.select_for_update().filter(
        pk=uid, is_active=True,
    ).first()
    if not cartoon or not user or day != day_at(timezone.now()).isoformat():
        return HttpResponse(status=204)
    key = f"share:{uid}:{day}"
    if not LeafEntry.objects.filter(key=key).exists() and not (
        LeafEntry.objects.filter(owner=user, kind="share",
                                 cartoon=cartoon).exists()
    ):
        transfer(user, 100, "share", cartoon.title, cartoon=cartoon, key=key)
    return HttpResponse(status=204)
