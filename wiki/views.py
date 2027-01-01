import re
import unicodedata
from io import BytesIO

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import IntegrityError, OperationalError
from django.db.models import F, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import (
    require_GET,
    require_POST,
    require_http_methods,
)
from PIL import Image, ImageOps

from cartoons import ratelimit
from cartoons import views as site
from cartoons.models import Comment
from cartoons.templatetags.cartoon_tags import (
    cartoons,
    display_name,
    profile_url,
)
from .models import Bookmark, Event, Name, Page, Picture, Revision
from .rendering import compare, people, render_text
from .services import (
    Conflict,
    can_create,
    pictures,
    revision,
    submit,
    visible,
)


def listing_url(kind):
    return reverse("wiki:list", args=[kind])


def chunk(request, qs):
    return Paginator(qs, 25).get_page(request.GET.get("page"))


def watched(user):
    return Bookmark.objects.filter(
        user=user, page__deleted=False, seen__isnull=False
    ).select_related("page__live", "seen")


def context(request):
    user = request.user
    ctx = {}
    if user.is_authenticated:
        ctx["decisions"] = (
            visible(user)
            .filter(
                author=user,
                reviewed__isnull=False,
                notified=False,
                page__deleted=False,
                hidden=False,
            )
            .count()
        )
        ctx["updates"] = (
            watched(user).exclude(seen_id=F("page__live_id")).count()
        )
    return ctx


@never_cache
@require_GET
def listing(request, kind):
    limited = ratelimit.hit(request, "wiki_read")
    if limited:
        return fail(limited, 429)
    user = request.user
    ctx = context(request)
    q = request.GET.get("q", "").strip()[:100]
    ctx.update(kind=kind, q=q)
    pages = (
        Page.objects.filter(deleted=False)
        .select_related("live")
        .order_by("title")
    )
    rows = visible(user).filter(page__deleted=False)
    if kind == "random":
        page = pages.order_by("?").first()
        return redirect(page.url() if page else reverse("wiki:index"))
    if kind in ("pages", "search"):
        if q:
            pages = pages.filter(
                Q(title__icontains=q) | Q(live__text__icontains=q)
            )
        ctx["pages"] = chunk(request, pages)
    elif kind == "changes":
        ctx["rows"] = chunk(request, rows.filter(state="public"))
    elif kind == "log":
        ctx["events"] = chunk(
            request,
            Event.objects.select_related("page", "actor").order_by("-id"),
        )
    elif kind in ("mine", "favorites", "watch", "drafts"):
        if not user.is_authenticated:
            raise PermissionDenied
        if kind == "drafts":
            return render(request, "wiki/drafts.html", ctx)
        if kind == "mine":
            ctx["rows"] = chunk(request, rows.filter(author=user))
            seen = [r.pk for r in ctx["rows"] if r.reviewed]
            Revision.objects.filter(pk__in=seen, author=user).update(
                notified=True
            )
        elif kind == "favorites":
            ctx["pages"] = chunk(
                request,
                pages.filter(bookmark__user=user, bookmark__favorite=True),
            )
        else:
            ctx["watches"] = chunk(
                request, watched(user).order_by("-page__live_id")
            )
    elif kind in ("queue", "deleted", "open", "stale"):
        if not user.is_staff:
            raise PermissionDenied
        if kind == "queue":
            ctx["rows"] = chunk(
                request, rows.filter(state="pending", hidden=False)
            )
        elif kind == "stale":
            ctx["rows"] = chunk(request, rows.filter(state="stale"))
        elif kind == "open":
            ctx["pages"] = chunk(request, pages.filter(live__major=0))
        else:
            ctx["pages"] = chunk(
                request, Page.objects.filter(deleted=True).order_by("title")
            )
    else:
        raise Http404
    return render(request, "wiki/list.html", ctx)


def lookup(title):
    if not title:
        return Page.objects.select_related("live").filter(
            home=True
        ).first() or Page(home=True, title="Главная")
    key = unicodedata.normalize("NFC", title).replace("_", " ").casefold()
    return get_object_or_404(
        Name.objects.select_related("page__live"), key=key
    ).page


def fail(message, status=409):
    return HttpResponse(
        str(message),
        status=status,
        content_type="text/plain; charset=utf-8",
    )


@never_cache
@ensure_csrf_cookie
@require_http_methods(["GET", "POST"])
def article(request, title="", action="", number="", other=""):
    user = request.user
    if request.method == "GET":
        limited = ratelimit.hit(request, "wiki_read")
        if limited:
            return fail(limited, 429)
    new = action == "create"
    page = Page() if new else lookup(title)
    if page.deleted and not user.is_staff:
        raise Http404
    if title and (page.home or title != page.title.replace(" ", "_")):
        url = page.url(action, number)
        return redirect(url + ("/" + other if other else ""))
    if (
        action in ("edit", "create", "manage", "pending")
        and not user.is_authenticated
    ):
        raise PermissionDenied
    if new and not can_create(user):
        return fail(
            "Создавать статьи можно через сутки после регистрации.", 403
        )
    if request.method == "POST":
        return post(request, page, action)
    ctx = context(request)
    ctx.update(page=page, action=action)
    if page.deleted:
        return render(request, "wiki/deleted.html", ctx)
    if not page.pk and not new and action != "edit":
        return render(request, "wiki/empty.html", ctx)
    live = page.live
    rows = (
        visible(user).filter(page=page)
        if page.pk
        else Revision.objects.none()
    )
    pending = rows.filter(state="pending", hidden=False)
    ctx["waiting"] = pending.count() if user.is_authenticated else 0
    if action in ("history", "pending"):
        ctx["rows"] = chunk(
            request, rows if action == "history" else pending
        )
        return render(request, "wiki/history.html", ctx)
    row = revision(page, user, number) if number else live
    if action in ("edit", "create"):
        if not live and not new and not user.is_staff:
            raise PermissionDenied
        if not number and ctx["waiting"]:
            ctx["choices"] = pending
            return render(request, "wiki/choose.html", ctx)
        review = request.GET.get("review") == "1" and user.is_staff
        if review and (not row or row.state != "pending"):
            raise Http404
        if row and row != live and (row.state != "pending" or row.hidden):
            raise Http404
        text = row.text if row else ""
        copy = request.GET.get("copy")
        if copy and live:
            source = revision(page, user, copy)
            if source.hidden or (
                source.author != user and not user.is_staff
            ):
                raise PermissionDenied
            text = source.text
        ctx.update(
            row=row,
            review=review,
            initial=text,
            title=request.GET.get("title", ""),
        )
        response = render(request, "wiki/edit.html", ctx)
        response["Content-Security-Policy"] = (
            "img-src 'self' data: blob:; object-src 'none'; "
            "base-uri 'self'; form-action 'self'"
        )
        return response
    if action == "manage" or not row:
        raise Http404
    ctx.update(row=row)
    if action == "diff":
        base = (
            revision(page, user, other)
            if other
            else rows.filter(pk=row.base_id).first()
        )
        if base and base.hidden:
            base = None
        ctx["base"] = base
        ctx["versions"] = rows.filter(hidden=False).only(
            "major", "minor", "page", "author", "reviewer", "parent"
        )[:200]
        ctx["diff"] = compare(base.text if base else "", row.text)
    else:
        ctx["body"], ctx["toc"] = render_text(row.text, request)
    if not action:
        if user.is_authenticated:
            pref = Bookmark.objects.filter(user=user, page=page).first()
            if pref and pref.seen_id and pref.seen_id < live.pk:
                Bookmark.objects.filter(
                    pk=pref.pk, seen_id__lt=live.pk
                ).update(seen=live)
            ctx["pref"] = pref
        ctx.update(
            focus_comment=site.page_focus_comment(request, page.topic),
            comment_sort=site._get_comment_sort(request),
            my_profile_url=(
                profile_url(user) if user.is_authenticated else ""
            ),
        )
    return render(request, "wiki/article.html", ctx)


def post(request, page, route):
    user = request.user
    if not user.is_authenticated:
        raise PermissionDenied
    action = request.POST.get("action")
    if route == "create" and action != "save":
        raise PermissionDenied
    if route not in ("edit", "create", "manage"):
        raise Http404
    if action in ("favorite", "watch") and page.pk and not page.deleted:
        pref, _ = Bookmark.objects.get_or_create(user=user, page=page)
        if action == "favorite":
            pref.favorite = not pref.favorite
            pref.save(update_fields=["favorite"])
        else:
            pref.seen = None if pref.seen_id else page.live
            pref.save(update_fields=["seen"])
        return redirect(page.url())
    limited = ratelimit.hit(request, "wiki_edit")
    if limited:
        return fail(limited, 429)
    try:
        row = submit(user, page, action, request.POST)
    except Conflict as exc:
        return fail(exc)
    except (IntegrityError, OperationalError):
        return fail(
            "Адрес занят или идёт другая запись. Обновите страницу."
        )
    if page.deleted:
        url = listing_url("deleted")
    else:
        url = page.url("pending" if row and row.state == "pending" else "")
    if request.headers.get("X-Wiki") == "editor":
        return JsonResponse({"url": url})
    return redirect(url)


@require_GET
def comments(request, pk):
    if pk > 2**63 - 1:
        raise Http404
    page = get_object_or_404(Page, pk=pk, deleted=False)
    return site._top_level_comments_response(
        request,
        Comment.objects.filter(cartoon=None, page=page.topic),
        cartoon_author_id=None,
        seen_cutoff=None,
    )


@require_POST
def add_comment(request, pk):
    if pk > 2**63 - 1:
        raise Http404
    page = get_object_or_404(Page, pk=pk, deleted=False)
    return site._create_comment(request, page=page.topic)


@require_GET
def users(request):
    q = request.GET.get("q", "").strip()[:40]
    if q and request.user.is_authenticated:
        qs = (
            get_user_model()
            .objects.filter(is_active=True)
            .filter(
                Q(username__istartswith=q)
                | Q(preference__display_name__istartswith=q)
            )
            .select_related("preference")
            .order_by("username")[:8]
        )
    else:
        qs = people(request.GET.getlist("id")[:60])
    groups = []
    if request.GET.get("studios") == "1":
        from cartoons.models import Studio

        items = Studio.objects.filter(closing=None, muted=False)
        if q and request.user.is_authenticated:
            items = items.filter(
                Q(handle__istartswith=q) | Q(name__istartswith=q)
            ).order_by("handle")[:8]
        else:
            items = items.filter(handle__in=request.GET.getlist("id")[:60])
        groups = [
            dict(id=s.handle, name=s.name, url=s.profile_url,
                 badge=s.badge_value)
            for s in items
        ]
    return JsonResponse(
        {
            "users": [
                {
                    "id": u.username,
                    "name": display_name(u),
                    "url": profile_url(u),
                    "badge": "fan" if getattr(
                        getattr(u, "preference", None), "has_fan_badge", False
                    ) else bool(
                        getattr(
                            getattr(u, "preference", None),
                            "has_pumpkin_badge",
                            False,
                        )
                    ),
                }
                for u in qs
            ] + groups
        }
    )


@login_required
@require_GET
def cards(request):
    ids = request.GET.getlist("id")
    if not 1 <= len(ids) <= 12 or not all(
        re.fullmatch(r"[1-9][0-9]{0,14}", v) for v in ids
    ):
        raise Http404
    return HttpResponse(cartoons({"request": request}, *ids))


@never_cache
@require_GET
def image(request, pk):
    if pk > 2**63 - 1:
        raise Http404
    obj = get_object_or_404(pictures(request.user), pk=pk)
    return HttpResponse(bytes(obj.data), content_type="image/webp")


@login_required
@require_POST
def upload(request):
    limited = ratelimit.hit(request, "wiki_image")
    if limited:
        return fail(limited, 429)
    file = request.FILES.get("image")
    if not file or file.size > 5 * 1024 * 1024:
        return fail("Нужен файл до 5 МБ.", 400)
    buf = BytesIO()
    try:
        with Image.open(file, formats=["PNG", "JPEG", "WEBP"]) as img:
            if (
                max(img.size) > 4096
                or img.width * img.height > 12000000
                or getattr(img, "is_animated", False)
            ):
                return fail("Проверьте размер и формат изображения.", 400)
            pic = ImageOps.exif_transpose(img).convert("RGBA")
            pic.info.clear()
            pic.thumbnail((1600, 1600))
            pic.save(buf, "WEBP", quality=90)
    except (OSError, ValueError, Image.DecompressionBombError, SyntaxError):
        return fail("Не удалось прочитать изображение.", 400)
    if buf.tell() > 2000000:
        return fail("Уменьшите изображение.", 400)
    obj = Picture.objects.create(owner=request.user, data=buf.getvalue())
    return JsonResponse({"id": obj.pk})
