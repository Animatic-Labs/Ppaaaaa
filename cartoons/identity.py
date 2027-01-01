import logging
from datetime import date

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from .models import Mute, Seat, Studio, StudioSettings
from .studios import active, check, members


class StudioIdentity:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.studio = None
        pk = request.session.get("active_studio")
        if pk and request.user.is_authenticated:
            seat = Seat.objects.select_related("studio__avatar").filter(
                studio_id=pk, user=request.user, state="member",
                studio__closing=None, studio__muted=False,
            ).first()
            if seat:
                request.studio = seat.studio
                roles = set(seat.roles)
                boss = request.studio.director_id == request.user.pk
                request.studio.can_mail = boss or seat.correspondent
                request.studio.can_follow = boss or bool(
                    roles & {"deputy", "works"}
                )
                access = request.studio.rules.get("money", "director")
                request.studio.can_spend = boss or access == "vote" or (
                    access == "staff" and bool(roles & {"money", "deputy"})
                )
            if not request.studio:
                request.session.pop("active_studio", None)
                if request.method == "POST":
                    from django.http import HttpResponseForbidden

                    return HttpResponseForbidden(
                        "Доступ к студии изменился. Обновите страницу."
                    )
        return self.get_response(request)


@login_required
@require_POST
def switch(request):
    pk = request.POST.get("studio", "")
    if pk:
        check(pk.isascii() and pk.isdigit() and len(pk) <= 12)
        s = get_object_or_404(
            Studio,
            pk=pk,
            seat__user=request.user,
            seat__state="member",
            closing=None,
            muted=False,
        )
        request.session["active_studio"] = s.pk
    else:
        request.session.pop("active_studio", None)
    url = request.POST.get("next", "")
    if url.startswith("/") and url_has_allowed_host_and_scheme(
        url, set()
    ):
        if url.partition("?")[0] == reverse("mail"):
            return redirect("mail")
        return redirect(url)
    return redirect("studios")


@login_required
@require_POST
def unblock(request, pk):
    from django.http import JsonResponse

    prefs = StudioSettings.objects.get_or_create(user=request.user)[0]
    prefs.blocked.remove(pk)
    return JsonResponse({"blocked": False})


def selected(request, data=None):
    s = getattr(request, "studio", None)
    if data and "expected_account" in data:
        check(data["expected_account"] == (str(s.pk) if s else "personal"))
    return s.pk if s else None


def locked(request):
    active(request.user)
    return get_object_or_404(
        Studio.objects.select_for_update(),
        pk=selected(request),
        seat__user=request.user,
        seat__state="member",
        closing=None,
        muted=False,
    )


def manager(request):
    s = locked(request)
    roles = s.seat_set.get(user=request.user).roles
    if s.director_id != request.user.pk and not set(roles) & {
        "deputy",
        "works",
    }:
        raise PermissionDenied
    return s


@transaction.atomic
def budget(request, op, pk, **fields):
    from .studios import apply, start

    s = locked(request)
    args = dict(id=pk, **fields)
    access = s.rules["money"]
    if access == "vote":
        from .studios import describe

        start(
            s, request.user, describe(op, args), "poll", op=op, args=args
        )
        return "Предложение отправлено на голосование."
    roles = s.seat_set.get(user=request.user).roles
    check(
        s.director_id == request.user.pk
        or (access == "staff" and set(roles) & {"money", "deputy"})
    )
    apply(s, request.user, op, args)
    return "Оплачено из бюджета студии."


@require_POST
@transaction.atomic
def appearance(request, pk):
    user = request.user
    check(user.is_authenticated and user.is_active and user.is_superuser)
    value = request.POST.get("scary_theme_allowed")
    check(value in ("0", "1"))
    studio = get_object_or_404(Studio.objects.select_for_update(), pk=pk)
    studio.scary_allowed = value == "1"
    if "pumpkin_badge_allowed" in request.POST:
        pumpkin = request.POST["pumpkin_badge_allowed"]
        check(pumpkin in ("0", "1"))
        studio.pumpkin_badge_allowed = pumpkin == "1"
        if pumpkin == "0" and studio.profile_badge == "pumpkin":
            studio.profile_badge = "none"
    if "fan_manual_until" in request.POST:
        raw = request.POST["fan_manual_until"]
        try:
            studio.fan_manual_until = (
                date.fromisoformat(raw) if raw else None
            )
        except ValueError:
            raise PermissionDenied
    studio.save(update_fields=[
        "scary_allowed", "scary", "pumpkin_badge_allowed",
        "profile_badge", "fan_manual_until",
    ])
    logging.getLogger(__name__).info(
        "Studio appearance access updated by user %s for studio %s: %s",
        user.pk, pk, studio.scary_allowed,
    )
    return redirect(studio.profile_url)


@never_cache
@require_GET
def profile(request, handle=None, pk=None):
    s = get_object_or_404(
        Studio.objects.select_related("avatar"),
        **({"handle": handle} if handle else {"pk": pk})
    )
    if s.closing and s.closing <= timezone.now():
        raise Http404
    user = request.user
    seat = (
        s.seat_set.filter(user=user).first()
        if user.is_authenticated
        else None
    )
    inside = seat and seat.state == "member"
    tabs = {
        "album": "Альбом",
        **({"all": "Все мульты"} if inside else {}),
        "comments": "Комментарии",
        "subscriptions": "Подписки",
        "followers": "Подписчики",
        "team": "Команда",
        "history": "История",
    }
    if inside:
        tabs["favorites"] = "Избранное"
    tab = request.GET.get("tab", "album")
    if tab not in tabs:
        raise Http404
    works = s.cartoon_set.visible().filter(is_draft=False)
    ctx = dict(
        s=s,
        seat=seat,
        inside=inside,
        tabs=tabs,
        tab=tab,
        total=works.count(),
        followers=s.followers.count() + s.studio_followers.count(),
        following_count=s.following.count() + s.subscriptions.count(),
        page_theme="scary" if s.scary else "default",
    )
    if user.is_authenticated:
        prefs = StudioSettings.objects.filter(user=user).first()
        source = request.studio or prefs
        ctx.update(
            following=source
            and source.following.filter(pk=s.pk).exists(),
            blocked=prefs and prefs.blocked.filter(pk=s.pk).exists(),
        )
    if tab in ("album", "all", "favorites"):
        if tab == "album":
            works = works.filter(in_album=True)
        if tab == "favorites":
            works = s.favorites.visible().filter(is_draft=False)
        items = (
            works.select_related("studio", "author", "daily_entry")
            .annotate(
                unique_views_count=Count("unique_views", distinct=True)
            )
            .order_by("-pk")
        )
    elif tab == "comments":
        items = (
            s.comment_set.filter(is_deleted=False)
            .exclude(cartoon__is_draft=True)
            .exclude(author_id__in=Mute.active().values("user_id"))
            .select_related("cartoon")
            .order_by("-pk")
        )
    elif tab == "team":
        from .studios import ROLES
        ctx["roles"] = ROLES
        items = members(s).select_related("user__preference")
    elif tab == "history":
        from .studios import history

        items = history(s)
    else:
        outgoing = tab == "subscriptions"
        ctx["groups"] = (
            s.following.all() if outgoing else s.studio_followers.all()
        )
        items = (
            s.subscriptions.order_by("username")
            if outgoing
            else s.followers.select_related("user").order_by(
                "user__username"
            )
        )
    ctx["items"] = Paginator(items, 12).get_page(request.GET.get("page"))
    return render(request, "cartoons/studio_profile.html", ctx)
