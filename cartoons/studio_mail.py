from django.contrib import messages
from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ObjectDoesNotExist
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from . import ratelimit
from .models import MailIgnore, Mute, Seat, Studio, UserBlock
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from django.db.models import Count, Exists, OuterRef
from datetime import timedelta
from .models import StudioPost, StudioTyping
from .mail import Compose
from .studios import active, action, check, log, number, members, DAY

CHAT = ("chat", "idea", "reply", "interest", "news", "theme", "entry")
DIRECT = ("incoming", "outgoing")


def unread_count(user, studio=None):
    rows = StudioPost.objects.filter(
        hidden=False, studio__closing=None, studio__muted=False
    )
    rooms = Q(unseen__user=user, unseen__state="member") & ~Q(
        author_id__in=Mute.active().values("user_id")
    )
    if studio:
        return (
            rows.filter(studio=studio)
            .filter(rooms | Q(kind="incoming", unread=True))
            .distinct()
            .count()
        )
    return (
        rows.filter(rooms | Q(kind="outgoing", peer=user, unread=True))
        .distinct()
        .count()
    )


@never_cache
@login_required
@require_GET
def picture(request, pk):
    post = get_object_or_404(
        StudioPost.objects.select_related("studio"),
        pk=pk,
        picture__isnull=False,
    )
    u = request.user
    allowed = False
    if not post.hidden and not post.studio.closing:
        if post.kind in CHAT:
            allowed = (
                members(post.studio).filter(user=u).exists()
                and not UserBlock.objects.filter(
                    blocker=u, blocked=post.author
                ).exists()
                and not Mute.active().filter(user=post.author).exists()
            )
        elif post.kind in DIRECT:
            allowed = u.pk == post.peer_id or authorized(post.studio, u)
    check(
        allowed
        or (
            u.is_superuser
            and post.studiopost_set.filter(kind="report").exists()
        )
    )
    return HttpResponse(bytes(post.picture), content_type="image/webp")


def sidebar(user, studio=None):
    seats = Seat.objects.filter(
        user=user, state="member", studio__closing=None
    ).select_related("studio__avatar")
    if studio:
        seats = seats.filter(studio=studio)
    seats = seats.annotate(
        pending=Count(
            "unread_posts", filter=Q(unread_posts__hidden=False)
        )
    )
    boxes = seats.filter(Q(correspondent=True) | Q(studio__director=user))
    received = Studio.objects.filter(
        studiopost__peer=user, studiopost__kind__in=DIRECT, closing=None
    ).distinct()
    direct = StudioPost.objects.filter(
        kind="incoming", studio_id=OuterRef("studio_id"), unread=True
    )
    boxes = boxes.annotate(has_mail=Exists(direct))
    if studio:
        received = received.none()
    received = received.annotate(
        has_mail=Exists(
            StudioPost.objects.filter(
                kind="outgoing",
                studio_id=OuterRef("pk"),
                peer=user,
                unread=True,
            )
        )
    )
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
        or s.ignored.filter(pk=peer.pk).exists()
        or s.ignored_by.filter(pk=peer.pk).exists()
        or UserBlock.objects.filter(
            Q(blocker=actor, blocked=peer)
            | Q(blocker=peer, blocked=actor)
        ).exists()
        or MailIgnore.objects.filter(
            Q(owner=actor, peer=peer) | Q(owner=peer, peer=actor)
        ).exists()
    )


def send_direct(s, u, peer, outgoing, text, files):
    active(u)
    check(not s.muted and (text or files))
    if outgoing:
        check(authorized(s, u) and not blocked(s, u, peer))
        check(not members(s).filter(user=u, silent=True).exists())
        check(
            members(s).filter(user=peer).exists()
            or s.studiopost_set.filter(
                peer=peer, kind="incoming"
            ).exists()
        )
    else:
        check(not s.blockers.filter(user=u).exists())
        recipients = [
            m.user
            for m in members(s)
            if (m.correspondent or m.user_id == s.director_id)
            and not blocked(s, m.user, u)
        ]
        check(recipients)
    return log(
        s,
        u,
        text,
        "outgoing" if outgoing else "incoming",
        peer=peer,
        unread=True,
        **files
    )


def attachment(request):
    if request.FILES and ratelimit.hit(request, "mail_picture"):
        raise ValueError("Слишком много картинок. Попробуйте позже.")
    data = request.POST.copy()
    data["body"] = data.get("text", "")
    form = Compose(data, request.FILES)
    if not form.is_valid():
        raise ValueError(
            " ".join(
                msg for errors in form.errors.values() for msg in errors
            )
        )
    result = {}
    if form.cleaned_data["picture"]:
        result["picture"] = form.cleaned_data["picture"]
    cartoon = form.cleaned_data["cartoon"]
    if cartoon:
        check(not cartoon.is_draft)
        result["attachment"] = cartoon
    return result


def typing(s, u, room, box, peer):
    active(u)
    check(not s.muted and peer)
    if room or box:
        check(members(s).filter(user=u, silent=False).exists())
    if not room:
        check(not blocked(s, u, peer))
    return StudioTyping.objects.filter(
        studio=s,
        author=u,
        channel=(
            "room" if room else ("box" if box else "peer") + str(peer.pk)
        ),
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
    other = (
        "room"
        if room
        else ("peer" if box else "box") + str(getattr(peer, "pk", 0))
    )
    writers = StudioTyping.objects.filter(
        studio=s, channel=other, expires__gt=timezone.now()
    ).exclude(author=u)
    if room:
        writers = writers.filter(
            author_id__in=members(s).values("user_id")
        ).exclude(
            author_id__in=UserBlock.objects.filter(blocker=u).values(
                "blocked_id"
            )
        )
    ignores = s.ignored if box else s.ignored_by
    quiet = (
        seat.quiet
        if room
        else peer and ignores.filter(pk=peer.pk).exists()
    )
    if not room and peer and blocked(s, u, peer):
        writers = writers.none()
    if request.method == "POST":
        op = request.POST.get("op")
        try:
            if op in ("ignore", "restore"):
                check(peer)
                with transaction.atomic():
                    s = Studio.objects.select_for_update().get(pk=s.pk)
                    if room:
                        seat.quiet = op == "ignore"
                        seat.save(update_fields=["quiet"])
                        if seat.quiet:
                            seat.unread_posts.clear()
                    else:
                        check(not box or authorized(s, u))
                        if op == "ignore":
                            ignores.add(peer)
                            posts.filter(
                                kind="incoming" if box else "outgoing"
                            ).update(unread=False)
                        else:
                            ignores.remove(peer)
                return redirect(request.get_full_path())
            if op == "read":
                through = number(request.POST.get("through"))
                rows = posts.filter(pk__lte=through)
                if room:
                    seat.unread_posts.remove(
                        *rows.filter(unseen=seat).values_list(
                            "pk", flat=True
                        )
                    )
                elif peer:
                    rows.filter(
                        kind="incoming" if box else "outgoing",
                        unread=True,
                    ).update(unread=False)
                return HttpResponse(status=204)
            if op == "typing":
                pulse = typing(s, u, room, box, peer)
                if request.POST.get("active") == "1":
                    now = timezone.now()
                    if not pulse.filter(
                        expires__gt=now + timedelta(seconds=4)
                    ).exists():
                        StudioTyping.objects.filter(
                            studio=s, author=u, expires__lte=now,
                        ).delete()
                        StudioTyping.objects.update_or_create(
                            studio=s,
                            author=u,
                            channel=(
                                "room"
                                if room
                                else ("box" if box else "peer")
                                + str(peer.pk)
                            ),
                            defaults={
                                "expires": now + timedelta(seconds=5)
                            },
                        )
                else:
                    pulse.delete()
                return HttpResponse(status=204)
            if ratelimit.hit(
                request, "mail" if op == "send" else "comment"
            ):
                raise ValueError("Слишком частые сообщения.")
            files = (
                attachment(request)
                if op
                in ("send", "chat", "idea", "theme", "news", "reply")
                else {}
            )
            with transaction.atomic():
                s = Studio.objects.select_for_update().get(
                    pk=s.pk, closing=None
                )
                if room:
                    check(op in (*CHAT, "enter", "hide", "report"))
                    if files:
                        request.attachment = files
                    post = action(request, s, None)
                    if files:
                        for name, value in files.items():
                            setattr(post, name, value)
                        post.save(update_fields=list(files))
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
                            files,
                        )
            if op in ("chat", "idea", "news", "theme", "send"):
                StudioTyping.objects.filter(
                    studio=s,
                    author=u,
                    channel=(
                        "room"
                        if room
                        else ("box" if box else "peer") + str(peer.pk)
                    ),
                ).delete()
            if op == "report":
                messages.success(
                    request, "Жалоба отправлена администрации."
                )
        except ValueError as exc:
            messages.error(request, str(exc))
        except (PermissionDenied, ObjectDoesNotExist):
            messages.error(
                request,
                "Проверьте права, блокировки и лимит сообщений.",
            )
        return redirect(request.get_full_path())
    from django.core.paginator import Paginator

    posts = (
        posts.defer("picture")
        .select_related("attachment")
        .annotate(
            has_image=Exists(
                StudioPost.objects.filter(
                    pk=OuterRef("pk"), picture__isnull=False
                )
            )
        )
    )
    if room:
        posts = posts.annotate(
            is_new=Exists(
                Seat.objects.filter(
                    pk=seat.pk, unread_posts=OuterRef("pk")
                )
            )
        )
    page = Paginator(posts.order_by("-pk"), 50).get_page(
        request.GET.get("page")
    )
    from .models import Cartoon

    visible = set(Cartoon.objects.visible().filter(
        pk__in=[p.attachment_id for p in page if p.attachment_id],
        is_draft=False,
    ).values_list("pk", flat=True))
    for p in page:
        if p.attachment_id not in visible:
            p.attachment = None
        if p.kind != "outgoing":
            from .views import _get_user_avatar_url

            p.face = _get_user_avatar_url(p.author)
        if not room:
            p.is_new = p.unread and p.kind == (
                "incoming" if box else "outgoing"
            )
        p.mine = (
            p.author_id == u.pk if room else (p.kind == "outgoing") == box
        )
    ctx = dict(
        s=s,
        room=room,
        box=box,
        partner=peer,
        quiet=quiet,
        seat=seat,
        channel=request.get_full_path(),
        site_url=settings.SITE_URL,
        writers=writers.select_related("author")[:3],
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
            .annotate(
                has_mail=Exists(
                    StudioPost.objects.filter(
                        studio=s,
                        peer_id=OuterRef("pk"),
                        kind="incoming",
                        unread=True,
                    )
                )
            )
            .order_by("-has_mail", "username")
        )
    ctx.update(sidebar(u, request.studio))
    return render(request, "cartoons/studio_mail.html", ctx)
