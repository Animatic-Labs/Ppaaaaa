from django.contrib import messages
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ObjectDoesNotExist
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from . import ratelimit
from .models import MailIgnore, Mute, Seat, Studio, UserBlock
from .notifications import notify
from .studios import active, action, check, log, number, members, DAY

CHAT = ("chat", "idea", "reply", "interest", "news", "theme", "entry")
DIRECT = ("incoming", "outgoing")


def sidebar(user):
    seats = Seat.objects.filter(
        user=user, state="member", studio__closing=None
    ).select_related("studio__avatar")
    boxes = seats.filter(Q(correspondent=True) | Q(studio__director=user))
    received = Studio.objects.filter(
        studiopost__peer=user, studiopost__kind__in=DIRECT, closing=None
    ).distinct()
    return dict(rooms=seats, boxes=boxes, received=received)


def authorized(s, u):
    return (
        members(s)
        .filter(user=u)
        .filter(Q(correspondent=True) | Q(studio__director=u))
        .exists()
    )


def blocked(s, actor, peer):
    return (
        s.blockers.filter(user=peer).exists()
        or UserBlock.objects.filter(
            Q(blocker=actor, blocked=peer)
            | Q(blocker=peer, blocked=actor)
        ).exists()
        or MailIgnore.objects.filter(
            Q(owner=actor, peer=peer) | Q(owner=peer, peer=actor)
        ).exists()
    )


def send_direct(s, u, peer, outgoing, text):
    active(u)
    check(not s.muted and 0 < len(text) <= 4000)
    if outgoing:
        check(authorized(s, u) and not blocked(s, u, peer))
        check(not members(s).filter(user=u, silent=True).exists())
        check(
            members(s).filter(user=peer).exists()
            or s.studiopost_set.filter(
                peer=peer, kind="incoming"
            ).exists()
        )
        recipients = [peer]
    else:
        check(not s.blockers.filter(user=u).exists())
        recipients = [
            m.user
            for m in members(s)
            if (m.correspondent or m.user_id == s.director_id)
            and not blocked(s, m.user, u)
        ]
        check(recipients)
    p = log(s, u, text, "outgoing" if outgoing else "incoming", peer=peer)
    for person in recipients:
        if person != u and getattr(
            getattr(person, "studiosettings", None), "alerts", True
        ):
            notify(
                person.pk,
                "studio",
                message="Новое сообщение",
                studio_event=p,
            )


def conversation(request):
    u = request.user
    room = "room" in request.GET
    box = "member" in request.GET and not room
    raw = request.GET.get("room" if room else "studio", "")
    check(raw.isascii() and raw.isdigit() and len(raw) <= 12)
    s = get_object_or_404(Studio, pk=raw, closing=None)
    seat = members(s).filter(user=u).first()
    if room:
        check(seat)
    if box:
        check(authorized(s, u))
    peer = u
    if box:
        key = request.GET.get("member")
        peer = (
            get_object_or_404(User, pk=number(key))
            if key and key.isascii() and key.isdigit() and len(key) <= 12
            else None
        )
        if peer:
            check(
                members(s).filter(user=peer).exists()
                or s.studiopost_set.filter(
                    peer=peer, kind__in=DIRECT
                ).exists()
            )
    posts = s.studiopost_set.filter(hidden=False).select_related(
        "author__preference", "cartoon"
    )
    if room:
        posts = (
            posts.filter(kind__in=CHAT)
            .exclude(
                author_id__in=UserBlock.objects.filter(blocker=u).values(
                    "blocked_id"
                )
            )
            .exclude(author_id__in=Mute.active().values("user_id"))
        )
    else:
        posts = posts.filter(kind__in=DIRECT, peer=peer)
    if request.method == "POST":
        op = request.POST.get("op")
        try:
            if ratelimit.hit(request, "comment"):
                raise ValueError("Слишком частые сообщения.")
            with transaction.atomic():
                s = Studio.objects.select_for_update().get(
                    pk=s.pk, closing=None
                )
                if room:
                    check(op in (*CHAT, "enter", "hide", "report"))
                    action(request, s, None)
                else:
                    check(peer and (not box or authorized(s, u)))
                    if op == "report":
                        p = posts.get(pk=number(request.POST.get("id")))
                        if not s.studiopost_set.filter(
                            parent=p, kind="report", author=u
                        ).exists():
                            log(s, u, p.text, "report", parent=p)
                    else:
                        check(
                            op == "send"
                            and request.POST.get("channel")
                            == request.get_full_path()
                        )
                        send_direct(
                            s,
                            u,
                            peer,
                            box,
                            request.POST.get("text", "").strip(),
                        )
            if op == "report":
                messages.success(
                    request, "Жалоба отправлена администрации."
                )
        except (PermissionDenied, ObjectDoesNotExist, ValueError):
            messages.error(
                request,
                "Проверьте права, блокировки и лимит сообщений.",
            )
        return redirect(request.get_full_path())
    from django.core.paginator import Paginator

    page = Paginator(posts.order_by("-pk"), 50).get_page(
        request.GET.get("page")
    )
    for p in page:
        if p.kind != "outgoing":
            from .views import _get_user_avatar_url

            p.face = _get_user_avatar_url(p.author)
        p.mine = (
            p.author_id == u.pk if room else (p.kind == "outgoing") == box
        )
    ctx = dict(
        s=s,
        room=room,
        box=box,
        partner=peer,
        seat=seat,
        channel=request.get_full_path(),
        page=page,
        stream=list(page)[::-1],
        mineworks=s.cartoon_set.discoverable().filter(author=u),
        can_news=seat and (u == s.director or "deputy" in seat.roles),
        can_hide=seat
        and (
            u == s.director
            or s.rules["chat"] == "vote"
            or (
                s.rules["chat"] == "staff"
                and set(seat.roles) & {"chat", "deputy"}
            )
        ),
        can_theme=s.studiopost_set.filter(
            author=u,
            kind="history",
            text__startswith="Художник месяца",
            created__gt=timezone.now() - 30 * DAY,
        ).exists(),
        now=timezone.now(),
    )
    if box:
        ctx["contacts"] = (
            User.objects.filter(
                Q(pk__in=members(s).values("user_id"))
                | Q(
                    pk__in=s.studiopost_set.filter(
                        kind__in=DIRECT
                    ).values("peer_id")
                )
            )
            .exclude(pk=u.pk)
            .order_by("username")
        )
    ctx.update(sidebar(u))
    return render(request, "cartoons/studio_mail.html", ctx)
