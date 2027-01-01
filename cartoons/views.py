from django.views.decorators.vary import vary_on_headers
from .notifications import notify
from .security_events import record as record_security
from .social import build_previews, paths, social_context
from django.shortcuts import render, get_object_or_404, redirect
from .rewards import remember_sender, share_url
from . import subscriptions
from .models import (
    Cartoon, CartoonFrame, CartoonLike, Comment, CommentLike, UserPreference,
    UserNote,
    Favorite, CartoonView, UserBlock, SiteSettings, ContestAppearance,
    BACKGROUND_BLACK, BACKGROUND_WHITE, normalize_frame_backgrounds,
    normalize_background,
)
from pathlib import Path
import gzip
import struct
from django.db.models import BinaryField, CharField
from django.db.models.functions import Cast, Concat, Substr
import json
import zlib
import logging
import re
import time
from collections import Counter
from .utils import create_gif_from_frames, create_avatar_gif, validate_frames
from .models import Mute
from . import admin_access, two_factor
from . import ratelimit, frame_uploads, sound, layers, daily_themes, trump
from django.contrib.auth.views import PasswordResetView
from django.contrib.auth import login, update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from .utils import send_verification_email
from .models import EmailVerificationToken
from .medals import medal_context, prepare_stacks
from .forms import CustomUserCreationForm
from django.contrib import messages
from django.utils import timezone
from django.core.paginator import Paginator
from django.core import signing
import os
from django.conf import settings
from django.http import (
    JsonResponse, HttpResponseForbidden, QueryDict, Http404, FileResponse,
    HttpResponse,
)
from django.template import engines
from django.utils.html import strip_tags

from django.views.decorators.http import require_POST, require_GET
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.cache import never_cache
from .ppaaaaa_export import (
    DOWNLOAD_EXTENSIONS, EXTENSIONS, ExportError, download_filename,
    write_cartoon_archive, write_cartoon_gif,
)
from django.db.models import (
    Count, Q, F, Case, When, Value, IntegerField, OuterRef, Subquery, Exists,
)
from django.db.models.functions import Coalesce
from django.template.loader import render_to_string
from django.db import transaction
from datetime import date, timedelta
from django.urls import reverse
from django.templatetags.static import static

logger = logging.getLogger(__name__)

# Сохранение мульта дольше этого - предупреждение в лог: на хостинге
# прокси обрывает долгие запросы (504), а по логу видно реальное время.
SLOW_SAVE_SECONDS = 10
JSON_BODY_LIMIT = 32 * 1024
GUEST_STATE_MAX_AGE = 24 * 60 * 60
GUEST_SEEN_LIMIT = 200
GUEST_SEEN_COOKIE = "guest_seen"
GUEST_FEED_COOKIE = "guest_feed"
GUEST_SORT_COOKIE = "comment_sort"


class JSONBodyTooLarge(Exception):
    """Тело JSON-ручки больше разрешённого; вызывающий отвечает 413."""


def _int_param(request, name, default, minimum=0, maximum=10 ** 6):
    """Целое из GET-параметра: мусор (?page=abc) - default, выход за
    диапазон обрезается (огромное число иначе роняет запрос к базе)."""
    try:
        value = int(request.GET.get(name, default))
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, value))


def _json_body(request, limit=JSON_BODY_LIMIT):
    """Тело JSON-ручки как объект. Читаем не больше limit байт и не
    полагаемся на DATA_UPLOAD_MAX_MEMORY_SIZE: оно поднято до 100 МиБ
    ради редактора, а коротким JSON-ручкам такой запас не нужен."""
    try:
        length = int(request.META.get("CONTENT_LENGTH") or 0)
    except (TypeError, ValueError):
        length = 0
    if length > limit:
        raise JSONBodyTooLarge
    raw = request.read(limit + 1)
    if len(raw) > limit:
        raise JSONBodyTooLarge
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return body if isinstance(body, dict) else None


def _json_too_large():
    return JsonResponse({"error": "Слишком большой запрос"}, status=413)


def _signed_cookie(request, name, salt):
    value = request.COOKIES.get(name)
    if not value:
        return None
    try:
        return signing.loads(value, salt=salt, max_age=GUEST_STATE_MAX_AGE)
    except signing.BadSignature:
        return None


def _set_signed_cookie(response, name, value, salt, request):
    response.set_cookie(
        name, signing.dumps(value, salt=salt, compress=True),
        max_age=GUEST_STATE_MAX_AGE, httponly=True,
        secure=request.is_secure(), samesite="Lax", path="/",
    )


def _guest_seen(request):
    if request.user.is_authenticated:
        return []
    value = _signed_cookie(request, GUEST_SEEN_COOKIE, "guest-seen")
    if not isinstance(value, list):
        return []
    seen = [
        pk for pk in value if type(pk) is int and pk > 0
    ]
    return seen[-GUEST_SEEN_LIMIT:]


def _feed_state(request):
    if request.user.is_authenticated:
        state = request.session.get("feed_history", {})
    else:
        state = _signed_cookie(request, GUEST_FEED_COOKIE, "guest-feed")
    return state if isinstance(state, dict) else {}


def _finish_guest_state(request, response):
    """Прикрепить гостевые истории к ответу без записи в django_session."""
    if getattr(request, "_guest_seen_state", None) is not None:
        _set_signed_cookie(
            response, GUEST_SEEN_COOKIE, request._guest_seen_state,
            "guest-seen", request,
        )
    if getattr(request, "_guest_feed_state", None) is not None:
        _set_signed_cookie(
            response, GUEST_FEED_COOKIE, request._guest_feed_state,
            "guest-feed", request,
        )
    return response


def _str_field(body, name):
    """Строковое поле JSON-объекта без пробелов по краям; не строка - ''."""
    value = body.get(name, '')
    return value.strip() if isinstance(value, str) else ''


def _get_user_avatar_url(user, default=None):
    """Возвращает URL GIF-аватара пользователя, с откатом на
    общесайтовый аватар по умолчанию (SiteSettings, задаётся
    суперпользователем в админке), а в конце - на статичную
    заглушку."""
    if user is not None:
        pref = getattr(user, 'preference', None)
        if pref and pref.avatar_gif:
            try:
                return pref.avatar_gif.url
            except Exception:
                pass
    if default is not None:
        return default
    site_settings = SiteSettings.objects.filter(pk=1).first()
    if site_settings and site_settings.default_avatar_gif:
        try:
            return site_settings.default_avatar_gif.url
        except Exception:
            pass
    return static('cartoons/images/default_avatar.png')


def _profile_url(user):
    return reverse('user_profile', args=[user.username])


def _user_theme(user):
    pref = getattr(user, 'preference', None)
    return pref.effective_theme if pref else 'default'


def _profile_badge(user):
    pref = getattr(user, 'preference', None)
    if pref and pref.has_fan_badge:
        return "fan"
    return bool(pref and pref.has_pumpkin_badge)


def _display_name(user):
    """Имя, которое видят другие: UserPreference.display_name, если
    задано, иначе C-key (User.username)."""
    if user is None:
        return ''
    pref = getattr(user, 'preference', None)
    if pref and pref.display_name:
        return pref.display_name
    return user.username


def _avatar_link_url(user):
    """Куда должен вести клик по аватарке пользователя: на мульт,
    выбранный в качестве аватара (UserPreference.avatar), если он
    есть - иначе на страницу профиля, так как отправлять клик
    некуда (это также покрывает общесайтовый аватар по умолчанию,
    который не является "его" мультом)."""
    if user is None:
        return None
    pref = getattr(user, 'preference', None)
    if pref and pref.avatar_id:
        return reverse('detail', args=[pref.avatar_id])
    return _profile_url(user)


def _frames_count(cartoon):
    return cartoon.frame_count


def _build_avatar_gif(cartoon, body):
    """Обрезает cartoon.preview по нормализованным
    left/top/right/bottom из body (каждое кламп(з)ится в [0, 1];
    некорректные/отсутствующие значения откатываются на весь кадр) и
    возвращает ContentFile GIF размера аватара."""
    def _clamp(v, default):
        try:
            v = float(v)
        except (TypeError, ValueError):
            v = default
        return max(0.0, min(1.0, v))

    left_n = _clamp(body.get('left', 0), 0.0)
    top_n = _clamp(body.get('top', 0), 0.0)
    right_n = _clamp(body.get('right', 1), 1.0)
    bottom_n = _clamp(body.get('bottom', 1), 1.0)
    return create_avatar_gif(
        cartoon.preview.path, left_n, top_n, right_n, bottom_n)


def _count_descendant_comments(comment_id, created_after=None):
    """Считает все вложенные ответы под комментарием, на любой
    глубине - соответствует тому, что удалит CASCADE-удаление
    родителя.

    Если задан created_after, считает только те, что созданы после
    этого момента (тоже на любой глубине) - используется для бейджа
    "непрочитанные ответы".
    """
    total = 0
    current_ids = [comment_id]
    while current_ids:
        qs = Comment.objects.filter(parent_id__in=current_ids)
        if created_after is not None:
            total += qs.filter(created_at__gt=created_after).count()
        current_ids = list(qs.values_list('id', flat=True))
        if created_after is None:
            total += len(current_ids)
    return total


def _clean_tags(tags):
    """Проверяет и очищает присланные пользователем теги: на выходе
    должен получиться список коротких простых строк, иначе
    валидация молча откатывается на [] вместо сохранения
    произвольного JSON, который потом попадёт в рендер."""
    if not isinstance(tags, list):
        return []
    cleaned = []
    for tag in tags[:20]:
        if not isinstance(tag, str):
            continue
        tag = tag.strip()[:30]
        if tag:
            cleaned.append(tag)
    return cleaned


SORT_LABELS = {
    'new': 'Новое',
    'popular': 'Популярное',
    'trending': 'Тренды',
    'trending_24h': 'Тренды 24ч',
}

REC_FILTERS = ("no_anonymous", "all", "author")


def _sort_cartoons(qs, sort):
    if sort == "new":
        return qs.order_by("-created_at", "-pk")
    likes_filter = Q()
    if sort == "trending":
        likes_filter = Q(
            created_at__gte=timezone.now() - timedelta(days=7))
    elif sort == "trending_24h":
        likes_filter = Q(
            created_at__gte=timezone.now() - timedelta(hours=24))
    likes = (
        CartoonLike.objects.filter(likes_filter, cartoon=OuterRef("pk"))
        .order_by().values("cartoon").annotate(c=Count("id")).values("c")
    )
    return qs.annotate(recent_likes=Coalesce(
        Subquery(likes, output_field=IntegerField()), 0,
    )).order_by("-recent_likes", "-created_at", "-pk")


def _with_unique_views(qs):
    views = (
        CartoonView.objects.filter(cartoon=OuterRef("pk"))
        .order_by().values("cartoon").annotate(c=Count("id")).values("c")
    )
    return qs.annotate(unique_views_count=Coalesce(
        Subquery(views, output_field=IntegerField()), 0,
    ))


def _unseen(request, qs):
    if request.user.is_authenticated:
        return qs.filter(~Exists(CartoonView.objects.filter(
            cartoon=OuterRef("pk"), user=request.user,
        )))
    return qs.exclude(pk__in=_guest_seen(request))


def _record_view(request, cartoon):
    Cartoon.objects.filter(pk=cartoon.pk).update(
        views_count=F("views_count") + 1)
    cartoon.refresh_from_db(fields=["views_count"])
    if request.user.is_authenticated:
        CartoonView.objects.get_or_create(cartoon=cartoon, user=request.user)
    else:
        seen = _guest_seen(request)
        if cartoon.pk not in seen:
            request._guest_seen_state = [*seen, cartoon.pk][
                -GUEST_SEEN_LIMIT:]


def _unseen_trump(request):
    bid = trump.active()
    if bid and _unseen(
        request, Cartoon.objects.discoverable().filter(pk=bid.cartoon_id),
    ).exists():
        return bid
    return None


@login_required
@require_POST
def dismiss_donation(request):
    UserPreference.objects.update_or_create(
        user=request.user,
        defaults={"donation_dismissed_at": timezone.now()},
    )
    return JsonResponse({"dismissed": True})


def index(request):
    if request.user.is_authenticated:
        pref, _ = UserPreference.objects.get_or_create(user=request.user)
        if 'sort' in request.GET:
            sort = request.GET['sort']
            if sort not in SORT_LABELS:
                sort = pref.index_sort
            elif sort != pref.index_sort:
                pref.index_sort = sort
                pref.save(update_fields=['index_sort'])
        else:
            sort = pref.index_sort
    else:
        sort = request.GET.get('sort', 'popular')
        if sort not in SORT_LABELS:
            sort = 'popular'

    cartoon_list = _with_unique_views(
        _sort_cartoons(Cartoon.objects.discoverable(), sort),
    )
    cartoon_list = cartoon_list.select_related(
        'author', 'author__preference', 'daily_entry',
    )
    cartoon_list = trump.prioritize(cartoon_list, trump.active())
    paginator = Paginator(cartoon_list, 12)
    page_number = request.GET.get('page')
    cartoons = paginator.get_page(page_number)

    news_file = os.path.join(settings.BASE_DIR, 'data', 'news.html')
    news_content = ''
    try:
        with open(news_file, 'r', encoding='utf-8') as f:
            news_content = f.read()
    except FileNotFoundError:
        news_content = '<p class="text-muted">Новостей пока нет.</p>'

    # Яркое объявление наверху заглавной - как и news.html, живёт вне
    # git (data/announcement.html, в .gitignore) и правится вручную на
    # сервере. Файла обычно нет - блок тогда просто не показывается.
    announcement_file = os.path.join(
        settings.BASE_DIR, 'data', 'announcement.html')
    announcement_content = ''
    try:
        with open(announcement_file, 'r', encoding='utf-8') as f:
            announcement_content = f.read().strip()
    except FileNotFoundError:
        pass

    return render(request, 'cartoons/index.html', {
        'cartoons': cartoons,
        "latest_comments": _latest_comments(request.user),
        'news_content': news_content,
        'announcement_content': announcement_content,
        'current_sort': sort,
        'sort_label': SORT_LABELS[sort],
    })


SUPER_TAGS = {
    "sound": "Со звуком",
    "one": "1",
}
SUPER_FILTERS = {
    "sound": Q(sound__clips__0__isnull=False),
    "one": Q(frame_count=1),
}


def _tag_contains_q(tag):
    """Q-условие "мульт содержит именно такой тег". JSONField
    lookup'ы contains/contained_by у Django не поддерживаются ни на
    SQLite, ни на MySQL - поэтому ищем не по структуре JSON, а по
    сериализованному тексту поля, требуя точные кавычки вокруг тега
    (`"тег"`), а не голую подстроку - иначе тег "кот" совпал бы с
    тегом "котёнок"."""
    return Q(tags__icontains='"' + tag + '"')


def _search_tag_mode(request):
    mode = request.GET.get('mode')
    if mode in ('and', 'or'):
        return mode
    if request.user.is_authenticated:
        try:
            return request.user.preference.search_tag_mode
        except UserPreference.DoesNotExist:
            pass
    return 'and'


def search(request):
    """Ищет по названию, описанию, тегам, нику/отображаемому имени
    автора и тексту (неудалённых) комментариев - одним OR-запросом по
    всей строке поиска целиком (без разбивки на слова: так и проще,
    и быстрее - не плодит JOIN'ы на каждое слово). Совпадение в
    названии поднимает мульт наверх выдачи, дальше - по свежести.

    Дополнительно фильтрует по тегам-капсулам из поисковой строки:
    "tag" - мульт должен содержать (режим И/ИЛИ, см. _search_tag_mode),
    "extag" - мульт не должен содержать ни один из них. Список тегов
    без q тоже валиден - тогда выдача строится только по тегам.

    JOIN на комментарии даёт по строке на каждый подходящий
    комментарий - убирается через distinct(). На объёмах одного сайта
    (не миллионы записей) укладывается в доли секунды без отдельного
    полнотекстового движка."""
    query = request.GET.get('q', '').strip()[:100]
    tags_in = [t.strip()[:30] for t in request.GET.getlist('tag')][:20]
    tags_in = [t for t in tags_in if t]
    tags_out = [t.strip()[:30] for t in request.GET.getlist('extag')][:20]
    tags_out = [t for t in tags_out if t]
    included = SUPER_TAGS.keys() & request.GET.getlist("super")
    excluded = SUPER_TAGS.keys() & request.GET.getlist("exsuper")
    searching = bool(query or tags_in or tags_out or included or excluded)
    if searching:
        limited = ratelimit.hit(request, 'search')
        if limited:
            if request.GET.get('ajax') == '1':
                return JsonResponse({'error': limited}, status=429)
            return HttpResponse(
                limited, status=429, content_type='text/plain; charset=utf-8')
    mode = _search_tag_mode(request)

    if request.user.is_authenticated and request.GET.get('mode') in (
            'and', 'or'):
        pref, _ = UserPreference.objects.get_or_create(user=request.user)
        if pref.search_tag_mode != mode:
            pref.search_tag_mode = mode
            pref.save(update_fields=['search_tag_mode'])

    if searching:
        cartoon_list = Cartoon.objects.discoverable()
        if query:
            # EXISTS не размножает мульт по комментариям, поэтому не нужен
            # DISTINCT и дорогой JOIN по всей таблице комментариев.
            comment_match = Exists(Comment.objects.filter(
                cartoon=OuterRef("pk"), is_deleted=False,
                text__icontains=query,
            ))
            cartoon_list = cartoon_list.filter(
                Q(title__icontains=query)
                | Q(description__icontains=query)
                | Q(tags__icontains=query)
                | Q(studio__name__icontains=query)
                | Q(studio=None, author__username__icontains=query)
                | Q(studio=None,
                    author__preference__display_name__icontains=query)
                | Q(comment_match)
            )
        filters = [_tag_contains_q(t) for t in tags_in]
        filters.extend(SUPER_FILTERS[key] for key in included)
        if mode == "or":
            tag_q = Q()
            for condition in filters:
                tag_q |= condition
            cartoon_list = cartoon_list.filter(tag_q)
        else:
            cartoon_list = cartoon_list.filter(*filters)
        for key in excluded:
            cartoon_list = cartoon_list.exclude(SUPER_FILTERS[key])
        for t in tags_out:
            cartoon_list = cartoon_list.exclude(_tag_contains_q(t))

        cartoon_list = (
            cartoon_list
            .select_related('author', 'author__preference')
            .annotate(
                title_match=Case(
                    When(title__icontains=query, then=Value(1)),
                    default=Value(0), output_field=IntegerField()),
            )
            .order_by('-title_match', '-created_at')
        )
    else:
        cartoon_list = Cartoon.objects.none()

    tag_cloud = []
    if searching:
        tag_counter = Counter()
        for taglist in cartoon_list.values_list('tags', flat=True):
            if isinstance(taglist, list):
                for t in taglist:
                    if isinstance(t, str) and t and t not in tags_in \
                            and t not in tags_out:
                        tag_counter[t] += 1
        tag_cloud = [t for t, _ in tag_counter.most_common(40)]

    if searching:
        cartoon_list = trump.prioritize(
            cartoon_list, trump.active(), single="one" in included,
        )
    paginator = Paginator(cartoon_list.select_related('daily_entry'), 16)
    cartoons = paginator.get_page(request.GET.get('page'))

    search_qd = QueryDict(mutable=True)
    if query:
        search_qd['q'] = query
    for t in tags_in:
        search_qd.appendlist('tag', t)
    for t in tags_out:
        search_qd.appendlist('extag', t)
    search_qd.setlist("super", sorted(included))
    search_qd.setlist("exsuper", sorted(excluded))
    search_qd['mode'] = mode

    context = {
        'cartoons': cartoons,
        'query': query,
        'tags_in': tags_in,
        'tags_out': tags_out,
        "searching": searching,
        "super_tags": [
            key for key, name in SUPER_TAGS.items()
            if key not in included | excluded
            and query.casefold() in name.casefold()
        ],
        'tag_cloud': tag_cloud,
        'search_tag_mode': mode,
        'search_qs': search_qd.urlencode(),
    }

    if request.GET.get('ajax') == '1':
        return JsonResponse({
            'results_html': render_to_string(
                'cartoons/_search_results.html', context, request=request),
            'tags_html': render_to_string(
                'cartoons/_tag_cloud.html', context, request=request),
        })

    return render(request, 'cartoons/search.html', context)


@require_POST
def set_search_tag_mode(request):
    """Отдельная ручка для сохранения режима И/ИЛИ без запуска
    поиска - нужна на страницах, отличных от страницы поиска, где
    кнопка переключения режима видна (она часть общей поисковой
    строки в шапке), но результатов для повторного поиска нет."""
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'login_required'}, status=401)
    mode = request.POST.get('mode')
    if mode not in ('and', 'or'):
        return JsonResponse({'error': 'bad_mode'}, status=400)
    pref, _ = UserPreference.objects.get_or_create(user=request.user)
    pref.search_tag_mode = mode
    pref.save(update_fields=['search_tag_mode'])
    return JsonResponse({'ok': True})


def _get_comment_sort(request):
    if request.user.is_authenticated:
        try:
            return request.user.preference.comment_sort
        except UserPreference.DoesNotExist:
            return 'popular'
    sort = _signed_cookie(request, GUEST_SORT_COOKIE, "comment-sort")
    return sort if sort in ('popular', 'newest') else 'popular'


@require_GET
@never_cache
def cartoon_frame(request, pk):
    params = request.GET
    raw = params.get("index", "")
    purpose = params.get("purpose", "view")
    if (
        not re.fullmatch(r"[0-9]{1,4}", raw)
        or int(raw) >= 5000
        or purpose not in {"view", "edit", "continue"}
        or any(len(params.getlist(k)) > 1 for k in (
            "index", "version", "purpose",
        ))
    ):
        raise Http404
    index = int(raw)
    # Viewing is public. Editing requires the same access
    # as opening the editor, including after logout or an avatar change.
    allowed = Cartoon.objects.filter(pk=pk)
    if purpose == "continue":
        allowed = allowed.continuable_by(request.user)
    if purpose == "edit":
        if not request.user.is_authenticated:
            return HttpResponseForbidden()
        allowed = allowed.filter(
            author_id=request.user.pk, used_as_avatar__isnull=True,
        )
    if params.get("layers") == "1":
        if purpose == "view" or index or "audio" in params:
            raise Http404
        item = get_object_or_404(allowed.only("updated_at", "layers"))
        if params.get("version") != item.updated_at.isoformat():
            return HttpResponse(status=409)
        if not item.layers:
            raise Http404
        return JsonResponse(item.layers, json_dumps_params={
            "ensure_ascii": False, "separators": (",", ":"),
        })
    if params.get("audio") == "1":
        return sound.response(allowed, index, params.get("version"))
    # A single SQL snapshot also detects a stale version when the requested
    # position disappeared in a shorter revision. Fetch only its own colour.
    image = CartoonFrame.objects.filter(
        cartoon_id=OuterRef("pk"), position=index,
    )
    cartoon = (
        allowed.only("updated_at", "frame_count")
        .annotate(
            png=Subquery(image.values("png")),
            cached_webp=Subquery(image.values("webp")),
            frame_pk=Subquery(image.values("pk")),
            color=F(f"frame_backgrounds__{index}"),
        )
        .first()
    )
    if not cartoon:
        if purpose == "edit":
            return HttpResponseForbidden()
        raise Http404
    version = cartoon.updated_at.isoformat()
    if params.get("version") != version:
        return HttpResponse(status=409)
    if (
        index >= cartoon.frame_count or not cartoon.png
        or not cartoon.png.startswith(b"\x89PNG\r\n\x1a\n")
    ):
        raise Http404
    webp = None
    if params.get("lossless") == "1":
        webp = cartoon.cached_webp
        if webp is None:
            limited = ratelimit.hit(request, 'frame_lossless')
            if limited:
                return HttpResponse(limited, status=429)
            from .ppaaaaa_export import lossless_frame

            webp = lossless_frame(cartoon.png)
            # b"" marks a checked frame for which PNG is already smaller.
            CartoonFrame.objects.filter(
                pk=cartoon.frame_pk, webp__isnull=True,
            ).update(webp=webp or b"")
    response = HttpResponse(
        webp or cartoon.png,
        content_type="image/webp" if webp else "image/png",
    )
    response["X-Frame-Background"] = normalize_background(cartoon.color)
    response["X-Frame-Version"] = version
    response["X-Content-Type-Options"] = "nosniff"
    return response


def _px_component(request):
    local = request.META.get("runlocal")
    if isinstance(local, dict) and local.get("local_px"):
        return True
    path = settings.BASE_DIR / "components/Panetix/web/panetix-player.js"
    return path.is_file()


def _frame_source(cartoon):
    # Fetch only the dimensions. Both components use the same revision.
    header = (
        CartoonFrame.objects.filter(cartoon_id=cartoon.pk, position=0)
        .annotate(header=Substr("png", 1, 24, output_field=BinaryField()))
        .values_list("header", flat=True).first()
    )
    width, height = 0, 0
    if (
        header and len(header) == 24
        and header.startswith(b"\x89PNG\r\n\x1a\n")
        and header[12:16] == b"IHDR"
    ):
        width, height = struct.unpack(">II", header[16:24])
    return {
        **({"sound": cartoon.sound} if cartoon.sound else {}),
        "url": reverse("cartoon_frame", args=[cartoon.pk]),
        "version": cartoon.updated_at.isoformat(),
        "count": cartoon.frame_count,
        "width": width,
        "height": height,
        "fps": cartoon.fps,
    }


def _detail_queryset():
    return Cartoon.objects.select_related(
        "author", "author__preference", "daily_entry__theme",
        "continuation_of", "continuation_of__author",
        "continuation_of__author__preference",
    )


@vary_on_headers("User-Agent")
def detail(request, pk):
    cartoon = get_object_or_404(_detail_queryset(), pk=pk)
    return _render_cartoon(request, cartoon)


def _feed_url(sort, pk=None, *, tag=None):
    url = reverse("feed") + f"?sort={sort}"
    if tag:
        url += f"&super={tag}"
    return f"{url}&cartoon={pk}" if pk else url


@never_cache
@require_GET
def feed(request):
    default_sort = (
        "trending_24h" if request.user.is_authenticated else "new"
    )
    sort = request.GET.get("sort", default_sort)
    if sort not in SORT_LABELS:
        sort = default_sort

    tag = request.GET.get("super")
    if tag not in SUPER_TAGS:
        tag = None
    single = tag == "one"

    def feed_url(pk=None):
        return _feed_url(sort, pk, tag=tag)

    # Only previously visited feed items can be opened via cartoon=.
    # Changing sort begins a new sequence, without forgetting views.
    state = _feed_state(request)
    viewer = request.user.pk if request.user.is_authenticated else None
    history = (
        [pk for pk in state.get("ids", []) if type(pk) is int and pk > 0][
            -100:]
        if state.get("sort") == sort and state.get("viewer") == viewer
        and state.get("super") == tag
        else []
    )
    eligible = _detail_queryset().discoverable().filter(
        author__isnull=False)
    if tag:
        eligible = eligible.filter(SUPER_FILTERS[tag])
    bid = trump.active()
    existing = set(eligible.filter(pk__in=history).values_list(
        "pk", flat=True))
    history = [pk for pk in history if pk in existing]
    current = _int_param(request, "cartoon", 0, maximum=2 ** 63 - 1)
    if current in history:
        cartoon = eligible.get(pk=current)
    else:
        candidates = _sort_cartoons(_unseen(request, eligible), sort)
        cartoon = trump.prioritize(
            candidates, bid, single=single,
        ).first()
        if cartoon and cartoon.pk not in history:
            history = [*history, cartoon.pk][-100:]
        if cartoon:
            state = {
                "sort": sort, "viewer": viewer, "ids": history,
                "super": tag,
            }
            if request.user.is_authenticated:
                request.session["feed_history"] = state
            else:
                request._guest_feed_state = state
            return _finish_guest_state(
                request, redirect(feed_url(cartoon.pk)))

    context = {
        "feed_mode": True, "feed_sort": sort, "sort_labels": SORT_LABELS,
        "feed_previous": None, "feed_next": feed_url(),
        "feed_tag": tag,
    }
    if not cartoon:
        if history:
            context["feed_previous"] = feed_url(history[-1])
        return _finish_guest_state(
            request, render(request, "cartoons/detail.html", context))

    position = history.index(cartoon.pk)
    if position:
        context["feed_previous"] = feed_url(history[position - 1])
    if position + 1 < len(history):
        context["feed_next"] = feed_url(history[position + 1])
    special = trump.active(single=True) if single else None
    context["feed_single"] = special and special.cartoon_id == cartoon.pk
    context["feed_trump"] = bool(bid and bid.cartoon_id == cartoon.pk)
    if cartoon.frame_count:
        following = history[position + 1:position + 4]
        saved = Cartoon.objects.in_bulk(following)
        upcoming = [saved[pk] for pk in following if pk in saved]
        if len(upcoming) < 3:
            unseen = _unseen(request, eligible).exclude(pk__in=history)
            ranked = trump.prioritize(
                _sort_cartoons(unseen, sort), bid, single=single,
            )
            upcoming.extend(ranked[:3 - len(upcoming)])
        context["feed_queue"] = {
            "previous": [
                reverse("cartoon_frame", args=[pk])
                for pk in history[max(0, position - 2):position]
            ],
            "next": [
                _frame_source(item) for item in upcoming if item.frame_count
            ],
        }
    return _render_cartoon(request, cartoon, context)


def _render_cartoon(request, cartoon, feed_context=None):
    pk = cartoon.pk
    _record_view(request, cartoon)
    # Comment read state is updated on leaving the normal detail page,
    # not here or on leaving the feed (which has no comments).
    likes_count = cartoon.likes.count()
    unique_views = cartoon.unique_views.count()
    if request.user.is_authenticated:
        user_liked = cartoon.likes.filter(user=request.user).exists()
    else:
        user_liked = False

    comment_sort = _get_comment_sort(request)
    public_name = (cartoon.studio.name if cartoon.studio_id
                   else _display_name(cartoon.author))
    if request.studio:
        user_favorited = request.studio.favorites.filter(pk=pk).exists()
        user_liked = False
    elif request.user.is_authenticated:
        user_favorited = cartoon.favorited_by.filter(
            user=request.user).exists()
    else:
        user_favorited = False

    fc = _frames_count(cartoon)
    studio_avatar = False
    if (cartoon.studio_id and request.user.is_authenticated
            and cartoon.in_album and not cartoon.is_draft
            and cartoon.preview and 1 <= cartoon.frame_count <= 10
            and cartoon.studio.avatar_id != pk):
        from .studios import members

        studio = cartoon.studio
        seat = members(studio).filter(user=request.user).first()
        policy = studio.rules["look"]
        studio_avatar = seat and (
            studio.director_id == request.user.pk or policy == "vote"
            or (policy == "staff" and {"look", "deputy"} & set(seat.roles))
        )
    can_set_as_avatar = (
        not cartoon.studio_id and not request.studio and
        request.user.is_authenticated
        and cartoon.author == request.user
        and 1 <= fc <= 10
    )

    is_used_as_avatar = cartoon.used_as_avatar.exists()

    if request.user.is_authenticated:
        try:
            _pref = request.user.preference
            rec_sort = _pref.rec_sort or 'trending'
            rec_filter = _pref.rec_filter
        except UserPreference.DoesNotExist:
            rec_sort = 'trending'
            rec_filter = "no_anonymous"
    else:
        rec_sort = 'trending'
        rec_filter = "no_anonymous"

    if rec_filter not in REC_FILTERS or (
        rec_filter == "author" and not cartoon.author_id
    ):
        rec_filter = "no_anonymous"

    # Продолжения показываются, кроме анонимных - для них нет ни
    # автора, ни ссылки на профиль, показывать особо нечего. Сам
    # список подгружается отдельным AJAX-запросом (get_continuations,
    # с пагинацией "Загрузить ещё" - как рекомендации), здесь нужно
    # только знать, показывать ли блок вообще.
    has_continuations = cartoon.continuations.visible().filter(
        author__isnull=False).exists()

    original = cartoon.continuation_of
    if original and Mute.active().filter(user_id=original.author_id).exists():
        original = None
    if original:
        cartoon.continuation_of.unique_views_count = (
            cartoon.continuation_of.unique_views.count())

    daily_theme = daily_themes.current()
    daily_can_submit = (
        daily_theme and request.user.is_authenticated
        and cartoon.author_id == request.user.pk
        and daily_themes.day_at(cartoon.created_at) == daily_theme.day
        and not daily_theme.entries.filter(author=request.user).exists()
    )
    context = {
        'cartoon': cartoon,
        'daily_theme': daily_theme,
        'daily_can_submit': daily_can_submit,
        "page_theme": (
            ("scary" if cartoon.studio.scary else "default")
            if cartoon.studio_id else _user_theme(cartoon.author)
        ),
        'likes_count': likes_count,
        'total_views': cartoon.views_count,
        'unique_views': unique_views,
        'user_liked': user_liked,
        'user_favorited': user_favorited,
        'comment_sort': comment_sort,
        "author_action": subscriptions.action(request.user, cartoon.author),
        'author_avatar_url': _get_user_avatar_url(cartoon.author),
        'author_profile_url': (
            _profile_url(cartoon.author) if cartoon.author else None),
        'author_avatar_link_url': _avatar_link_url(cartoon.author),
        "studio_avatar": studio_avatar,
        'can_set_as_avatar': can_set_as_avatar,
        'is_used_as_avatar': is_used_as_avatar,
        'rec_sort': rec_sort,
        'rec_filter': rec_filter,
        'can_delete_cartoon': (request.user.is_authenticated
                               and request.user.is_staff),
        'can_moderate_comments': (
            request.user.is_authenticated
            and cartoon.author == request.user),
        'my_profile_url': (
            _profile_url(request.user)
            if request.user.is_authenticated else None),
        "og_url": settings.SITE_URL.rstrip("/") + reverse("detail", args=[pk]),
        "share_url": share_url(
            request.user, pk,
            settings.SITE_URL.rstrip("/") + reverse("detail", args=[pk]),
        ),
        **social_context(cartoon, request),
        "og_description": (
            f"{public_name or 'Аноним'} · "
            f"Лайков - {likes_count} · "
            f"{cartoon.description[:200] or cartoon.title}"
        ),
        'continuation_original': original,
        'has_continuations': has_continuations,
    }
    if cartoon.frame_count:
        context["px_component"] = _px_component(request)
        if context["px_component"]:
            context["frame_source"] = _frame_source(cartoon)
        context["frame_count"] = _frames_count(cartoon)
        context["file_extensions"] = DOWNLOAD_EXTENSIONS
        context["frame_version"] = cartoon.updated_at.isoformat()
        context['show_download_cartoon'] = (
            cartoon.author_id is None or (
                request.user.is_authenticated and (
                    request.user.is_superuser
                    or cartoon.author_id == request.user.pk
                )
            )
        )
    context["super_tags"] = []
    if cartoon.sound and cartoon.sound.get("clips"):
        context["super_tags"].append("sound")
    if cartoon.frame_count == 1:
        context["super_tags"].append("one")
    if isinstance(cartoon.tags, list) and cartoon.tags:
        context['sorted_tags'] = sorted(
            t for t in cartoon.tags if isinstance(t, str))
    context.update(medal_context(request.user, cartoon, _get_user_avatar_url))
    if request.studio:
        context["medal_price"] = context["medal_value"]
        context["can_give"] = (
            request.studio.can_spend
            and cartoon.studio_id != request.studio.pk
            and cartoon.author_id != request.user.pk
            and not cartoon.medals.filter(studio=request.studio).exists()
        )
        context["author_action"] = None
        if cartoon.author and request.studio.can_follow:
            context["author_action"] = (
                "unsubscribe" if request.studio.subscriptions.filter(
                    pk=cartoon.author_id).exists() else "subscribe"
            )
    if feed_context:
        context.update(feed_context)
    focus = request.GET.get("comment", "")
    if (focus.isascii() and focus.isdecimal() and len(focus) <= 18
            and cartoon.comments.filter(pk=int(focus)).exists()):
        context["focus_comment"] = int(focus)
    response = render(request, "cartoons/detail.html", context)
    return _finish_guest_state(
        request, remember_sender(request, response))


@never_cache
@require_POST
@csrf_protect
def download_cartoon(request, pk):
    """Downloads require login; authored cartoons require author or admin."""
    user = request.user
    if not user.is_authenticated:
        return HttpResponseForbidden("Требуется вход в аккаунт.")
    # Filter before loading a potentially large JSON frame field.
    allowed = Cartoon.objects.all()
    if not user.is_superuser:
        allowed = allowed.filter(
            Q(author_id=user.pk) | Q(author_id__isnull=True)
        )
    get_object_or_404(allowed.only('pk'), pk=pk)
    extension = request.POST.get("extension", EXTENSIONS[0])
    if extension not in DOWNLOAD_EXTENSIONS:
        return HttpResponse('Недопустимое расширение.', status=400)
    limited = ratelimit.hit(request, 'cartoon_download')
    if limited:
        return HttpResponse(limited, status=429)
    cartoon = get_object_or_404(allowed, pk=pk)
    try:
        gif = extension == ".gif"
        writer = write_cartoon_gif if gif else write_cartoon_archive
        archive = writer(cartoon)
    except ExportError as exc:
        return HttpResponse(str(exc), status=422)
    return FileResponse(archive, as_attachment=True,
                        filename=download_filename(cartoon, extension),
                        content_type="image/gif" if gif else "application/zip")


@require_POST
def delete_cartoon(request, pk):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'login_required'}, status=401)
    if not request.user.is_staff:
        return JsonResponse({'error': 'forbidden'}, status=403)
    cartoon = get_object_or_404(Cartoon, pk=pk)
    if not two_factor.action_allowed(request):
        return two_factor.denied()
    cartoon.delete()
    return JsonResponse({'ok': True, 'redirect_url': reverse('index')})


@require_POST
def delete_own_cartoon(request, pk):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'login_required'}, status=401)
    cartoon = get_object_or_404(Cartoon, pk=pk)
    if cartoon.author != request.user:
        return JsonResponse({'error': 'forbidden'}, status=403)
    if not two_factor.action_allowed(request):
        return two_factor.denied()
    cartoon.delete()
    return JsonResponse({'ok': True, 'redirect_url': reverse('index')})


@require_GET
def get_recommendations(request, pk):
    limited = ratelimit.hit(request, 'recommendations')
    if limited:
        return JsonResponse({'error': limited}, status=429)
    cartoon = get_object_or_404(Cartoon, pk=pk)
    if cartoon.is_draft:
        return JsonResponse({"html": "", "empty": True, "has_next": False})
    author_filter = request.GET.get("filter", "no_anonymous")
    if author_filter not in REC_FILTERS or (
        author_filter == "author" and not cartoon.author_id
    ):
        author_filter = "no_anonymous"
    sort = request.GET.get("sort", "trending")
    if sort not in SORT_LABELS:
        sort = "trending"
    page = _int_param(request, "page", 1, minimum=1)
    per_page = 10

    if request.user.is_authenticated:
        pref, _ = UserPreference.objects.get_or_create(user=request.user)
        pref.rec_sort = sort
        pref.rec_filter = author_filter
        pref.save(update_fields=["rec_sort", "rec_filter"])

    qs = Cartoon.objects.discoverable().exclude(pk=pk)
    if author_filter == "author":
        if cartoon.studio_id:
            qs = qs.filter(studio=cartoon.studio)
        else:
            qs = qs.filter(author=cartoon.author, studio=None)
    elif author_filter == "no_anonymous":
        qs = qs.filter(author__isnull=False)

    qs = _with_unique_views(_sort_cartoons(qs, sort))
    if request.user.is_authenticated:
        qs = qs.annotate(is_viewed=Exists(CartoonView.objects.filter(
            cartoon=OuterRef("pk"), user=request.user,
        )))
    else:
        qs = qs.annotate(is_viewed=Case(
            When(
                pk__in=_guest_seen(request),
                then=Value(1),
            ),
            default=Value(0), output_field=IntegerField(),
        ))
    qs = qs.order_by("is_viewed", *qs.query.order_by)

    qs = qs.select_related(
        "author", "author__preference", "daily_entry",
        "author__preference__avatar",
    )
    qs = trump.prioritize(qs, _unseen_trump(request))

    start = (page - 1) * per_page
    end = start + per_page
    # +1 лишний, чтобы узнать has_next без отдельного count() на всём
    # (потенциально большом) отсортированном/аннотированном qs
    page_qs = list(qs[start:end + 1])
    has_next = len(page_qs) > per_page
    page_qs = page_qs[:per_page]
    prepare_stacks(page_qs)

    show_author = (author_filter != 'author')
    html = ''.join(
        render_to_string('cartoons/cartoon_card.html',
                         {'cartoon': c,
                          'show_author': show_author,
                          'compact': True},
                         request=request)
        for c in page_qs
    )

    return JsonResponse({
        'html': html,
        'empty': (page == 1 and len(page_qs) == 0),
        'has_next': has_next,
    })


@require_GET
def get_continuations(request, pk):
    """Продолжения этого мульта - отдельный блок на странице мульта,
    между "Оригинал" и "Рекомендации", с пагинацией "Загрузить ещё"
    как у рекомендаций (see get_recommendations)."""
    limited = ratelimit.hit(request, 'recommendations')
    if limited:
        return JsonResponse({'error': limited}, status=429)
    get_object_or_404(Cartoon, pk=pk)
    try:
        page = _int_param(request, 'page', 1, minimum=1)
    except (TypeError, ValueError):
        page = 1
    per_page = 10

    qs = (
        Cartoon.objects.visible().filter(
            continuation_of_id=pk, author__isnull=False)
        .select_related('author', 'author__preference', 'daily_entry')
        .annotate(unique_views_count=Count('unique_views', distinct=True))
        .order_by('-created_at'))

    start = (page - 1) * per_page
    end = start + per_page
    page_qs = list(qs[start:end + 1])
    has_next = len(page_qs) > per_page
    page_qs = page_qs[:per_page]
    prepare_stacks(page_qs)

    html = ''.join(
        render_to_string('cartoons/cartoon_card.html',
                         {'cartoon': c, 'show_author': True,
                          'compact': True},
                         request=request)
        for c in page_qs
    )

    return JsonResponse({
        'html': html,
        'empty': (page == 1 and len(page_qs) == 0),
        'has_next': has_next,
    })


@require_POST
@transaction.atomic
def toggle_cartoon_like(request, pk):
    if request.studio:
        return JsonResponse({"error": "Лайки только личные"}, status=403)
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'login_required'}, status=401)

    limited = ratelimit.hit(request, 'like')
    if limited:
        return JsonResponse({'error': limited}, status=429)

    cartoon = get_object_or_404(
        Cartoon.objects.select_for_update(), pk=pk, is_draft=False,
    )
    with daily_themes.before_like(cartoon):
        like, created = CartoonLike.objects.get_or_create(
            cartoon=cartoon, user=request.user
        )
        if not created:
            like.delete()
            liked = False
        else:
            liked = True

    return JsonResponse({'liked': liked, 'count': cartoon.likes.count()})


def _get_seen_cutoff(request, cartoon):
    """Таймстамп "последнего просмотра комментариев" автора мульта,
    но только для самого автора - все остальные получают None, то
    есть "не считать/не показывать бейдж непрочитанных". У страниц
    (cartoon=None) хозяина нет - тоже None."""
    if (cartoon is not None
            and request.user.is_authenticated
            and cartoon.author_id == request.user.id):
        return cartoon.author_last_seen_comments
    return None


def _serialize_comment(comment, request, current_level=0,
                       max_inline_level=2, root_level=0,
                       cartoon_author_id=None, seen_cutoff=None):
    """Сериализует комментарий с вложенными ответами до
    max_inline_level.

    seen_cutoff (datetime или None) - таймстамп "последнего
    просмотра комментариев" автора мульта, захваченный в начале
    визита на эту страницу - используется для подсчёта
    new_replies_count (ответы на любой глубине, созданные после
    этого момента). Имеет смысл/передаётся только когда текущий
    зритель - автор мульта; None означает "не показывать бейдж
    непрочитанных" для всех остальных.
    """
    if request.user.is_authenticated:
        user_liked = comment.likes.filter(user=request.user).exists()
    else:
        user_liked = False

    author_url = _profile_url(comment.author) if comment.author else None

    likes_count = comment.likes_count

    replies_data = []
    has_more_replies = False
    has_deeper_replies = False
    per_used = 0

    if current_level < max_inline_level:
        rel = current_level - root_level
        per_used = 2 if rel == 0 else 1
        per_load = 3
        qs = comment.replies.select_related(
            'author', 'author__preference', 'author__preference__avatar')
        if request.user.is_authenticated:
            qs = qs.annotate(
                is_mine=Case(
                    When(
                        author=request.user,
                        then=Value(0)),
                    default=Value(1),
                    output_field=IntegerField())
            ).order_by('is_mine', '-is_pinned', '-likes_count', 'created_at')
        else:
            qs = qs.order_by('-is_pinned', '-likes_count', 'created_at')
        total_r = qs.count()
        has_more_replies = total_r > per_used
        for r in qs[:per_used]:
            replies_data.append(
                _serialize_comment(
                    r,
                    request,
                    current_level + 1,
                    max_inline_level,
                    root_level,
                    cartoon_author_id,
                    seen_cutoff))
    elif current_level == max_inline_level:
        has_deeper_replies = comment.replies.exists()

    # Удалённый автором комментарий: текст и личность автора скрыты,
    # но лайки/закреп/ответы остаются рабочими (см. is_deleted ниже,
    # реальная строка в БД не удаляется - иначе пропали бы ответы).
    if comment.is_deleted:
        is_own = False
        display_text = 'Комментарий удалён'
        display_author_url = None
        display_avatar_url = _get_user_avatar_url(None)
        display_avatar_link_url = None
    else:
        is_own = (request.user.is_authenticated
                  and comment.author_id == request.user.id)
        display_text = comment.text
        display_author_url = author_url
        display_avatar_url = _get_user_avatar_url(comment.author)
        display_avatar_link_url = _avatar_link_url(comment.author)

    if comment.studio_id and not comment.is_deleted:
        display_author_url = comment.studio.profile_url
        display_avatar_url = comment.studio.avatar_url
        display_avatar_link_url = display_author_url
    is_cartoon_author = (
        request.user.is_authenticated
        and cartoon_author_id is not None
        and request.user.id == cartoon_author_id)
    # На страницах (комментарий без мульта) хозяина нет - закрепляют
    # администраторы.
    can_pin = is_cartoon_author or (
        comment.cartoon_id is None and request.user.is_authenticated
        and request.user.is_staff)
    can_delete = request.user.is_authenticated and request.user.is_staff
    can_delete_own = (
        not comment.is_deleted
        and (is_own or (is_cartoon_author and not is_own
                        and comment.author_id is not None)))

    can_block_author = (
        not comment.is_deleted
        and request.user.is_authenticated
        and comment.author_id is not None
        and comment.author_id != request.user.id
        and not comment.author.is_staff)
    author_pref = (
        getattr(comment.author, 'preference', None)
        if can_block_author else None)
    show_block_label = not comment.studio_id and can_block_author and (
        is_cartoon_author or (author_pref and author_pref.is_troll))
    is_blocked_author = show_block_label and UserBlock.objects.filter(
        blocker=request.user, blocked=comment.author).exists()

    total_replies_count = _count_descendant_comments(comment.id)
    new_replies_count = (
        _count_descendant_comments(comment.id, created_after=seen_cutoff)
        if seen_cutoff is not None else 0)

    return {
        'id': comment.id,
        'author': '' if comment.is_deleted else comment.display_author(),
        'author_badge': (not comment.is_deleted and (
            comment.studio.badge_value if comment.studio_id
            else _profile_badge(comment.author)
        )),
        "staff_actor": (
            comment.author.username
            if request.user.is_staff and comment.studio_id and comment.author
            else None
        ),
        'author_url': display_author_url,
        'avatar_url': display_avatar_url,
        'avatar_link_url': display_avatar_link_url,
        'text': display_text,
        'is_deleted': comment.is_deleted,
        'is_edited': comment.is_edited,
        'is_pinned': comment.is_pinned,
        'is_own': is_own,
        'can_pin': can_pin,
        'can_delete': can_delete,
        "mute_url": reverse("mute_comment", args=[comment.pk])
        if can_delete and can_block_author else None,
        'can_delete_own': can_delete_own,
        'show_block_label': show_block_label,
        'is_blocked_author': is_blocked_author,
        'block_url': (
            reverse(
                'toggle_block_user', args=[comment.author.username])
            if show_block_label else None),
        'created_at': comment.created_at.strftime('%d.%m.%Y %H:%M'),
        'likes_count': likes_count,
        'user_liked': user_liked,
        'level': comment.level,
        'per_used': per_used,
        'per_load': per_load if current_level < max_inline_level else 3,
        'replies': replies_data,
        'has_more_replies': has_more_replies,
        'has_deeper_replies': has_deeper_replies,
        'replies_count': total_replies_count,
        'new_replies_count': new_replies_count,
    }


@require_GET
def get_comments(request, pk):
    cartoon = get_object_or_404(Cartoon, pk=pk, is_draft=False)
    return _top_level_comments_response(
        request, Comment.objects.filter(cartoon=cartoon),
        cartoon_author_id=cartoon.author_id,
        seen_cutoff=_get_seen_cutoff(request, cartoon))


def _top_level_comments_response(request, base_qs, cartoon_author_id,
                                 seen_cutoff):
    """Страница верхнеуровневых комментариев из base_qs (комментарии
    одного мульта или одной страницы) - общий ответ для get_comments
    и get_page_comments."""
    limited = ratelimit.hit(request, 'thread_read')
    if limited:
        return JsonResponse({'error': limited}, status=429)
    page = _int_param(request, 'page', 1, minimum=1)
    sort = request.GET.get('sort', 'popular')
    per_page = 10

    qs = base_qs.filter(parent=None).select_related(
        'author', 'author__preference', 'author__preference__avatar'
    )
    if request.user.is_authenticated:
        qs = qs.annotate(
            is_mine=Case(
                When(
                    author=request.user,
                    then=Value(0)),
                default=Value(1),
                output_field=IntegerField())
        )
        if sort == 'newest':
            qs = qs.order_by('is_mine', '-is_pinned', '-created_at')
        else:
            qs = qs.order_by(
                'is_mine',
                '-is_pinned',
                '-likes_count',
                '-created_at')
    else:
        if sort == 'newest':
            qs = qs.order_by('-is_pinned', '-created_at')
        else:
            qs = qs.order_by('-is_pinned', '-likes_count', '-created_at')

    total = qs.count()
    start = (page - 1) * per_page
    end = start + per_page
    comments = list(qs[start:end])

    data = [
        _serialize_comment(
            c,
            request,
            max_inline_level=0,
            cartoon_author_id=cartoon_author_id,
            seen_cutoff=seen_cutoff) for c in comments]

    return JsonResponse({
        'comments': data,
        'has_next': end < total,
        'total': total,
    })


@require_GET
def get_replies(request, comment_pk):
    limited = ratelimit.hit(request, 'thread_read')
    if limited:
        return JsonResponse({'error': limited}, status=429)
    parent = get_object_or_404(
        Comment.objects.exclude(cartoon__is_draft=True)
        .select_related('cartoon'),
        pk=comment_pk)

    try:
        per_page = int(request.GET.get('per_page', 0))
        if per_page < 1 or per_page > 50:
            raise ValueError
    except (ValueError, TypeError):
        per_page = 10

    try:
        offset = _int_param(request, 'offset', 0)
    except (ValueError, TypeError):
        offset = 0

    qs = parent.replies.select_related(
        'author',
        'author__preference',
        'author__preference__avatar')
    if request.user.is_authenticated:
        qs = qs.annotate(
            is_mine=Case(
                When(
                    author=request.user,
                    then=Value(0)),
                default=Value(1),
                output_field=IntegerField())
        ).order_by('is_mine', '-is_pinned', '-likes_count', 'created_at')
    else:
        qs = qs.order_by('-is_pinned', '-likes_count', 'created_at')

    total = qs.count()
    start = offset
    end = offset + per_page
    replies = list(qs[start:end])

    child_level = parent.level + 1
    cartoon_author_id = parent.cartoon.author_id if parent.cartoon else None
    seen_cutoff = _get_seen_cutoff(request, parent.cartoon)
    data = [
        _serialize_comment(
            r,
            request,
            current_level=child_level,
            max_inline_level=0,
            cartoon_author_id=cartoon_author_id,
            seen_cutoff=seen_cutoff) for r in replies]

    return JsonResponse({'comments': data, 'has_next': end < total})


@require_GET
def get_thread(request, comment_pk):
    """Возвращает ветку для модалки: корневой комментарий +
    постраничные прямые ответы на большой глубине вложенности."""
    limited = ratelimit.hit(request, 'thread_read')
    if limited:
        return JsonResponse({'error': limited}, status=429)
    root = get_object_or_404(
        Comment.objects.exclude(cartoon__is_draft=True)
        .select_related('cartoon'),
        pk=comment_pk)
    page = _int_param(request, 'page', 1, minimum=1)
    per_page = 10

    qs = root.replies.select_related(
        'author',
        'author__preference',
        'author__preference__avatar')
    if request.user.is_authenticated:
        qs = qs.annotate(
            is_mine=Case(
                When(
                    author=request.user,
                    then=Value(0)),
                default=Value(1),
                output_field=IntegerField())
        ).order_by('is_mine', '-is_pinned', '-likes_count', 'created_at')
    else:
        qs = qs.order_by('-is_pinned', '-likes_count', 'created_at')

    per_page = 3
    total = qs.count()
    start = (page - 1) * per_page
    end = start + per_page
    replies = list(qs[start:end])

    cartoon_author_id = root.cartoon.author_id if root.cartoon else None
    seen_cutoff = _get_seen_cutoff(request, root.cartoon)
    max_inline = root.level + 3
    child_level = root.level + 1
    replies_data = [
        _serialize_comment(
            r,
            request,
            current_level=child_level,
            max_inline_level=max_inline,
            root_level=child_level,
            cartoon_author_id=cartoon_author_id,
            seen_cutoff=seen_cutoff) for r in replies]

    root_data = _serialize_comment(
        root,
        request,
        current_level=root.level,
        max_inline_level=root.level - 1,
        root_level=root.level,
        cartoon_author_id=cartoon_author_id,
        seen_cutoff=seen_cutoff)
    root_data['replies'] = replies_data
    root_data['has_more_replies'] = end < total
    root_data['per_used'] = per_page
    root_data['per_load'] = per_page

    return JsonResponse(
        {'root': root_data, 'has_next': end < total, 'page': page})


@require_POST
@transaction.atomic
def add_comment(request, pk):
    cartoon = get_object_or_404(
        Cartoon.objects.select_for_update(), pk=pk, is_draft=False,
    )
    return _create_comment(request, cartoon=cartoon)


def _commenting_muted(user):
    # Выдача мута блокирует эту же строку перед изменением комментария.
    User.objects.select_for_update().only("pk").get(pk=user.pk)
    return Mute.active().filter(user=user).exists()


@transaction.atomic
def _create_comment(request, cartoon=None, page=''):
    """Создаёт комментарий к мульту (cartoon) или к странице (page) -
    общее для add_comment и add_page_comment."""
    if not request.user.is_authenticated:
        return JsonResponse(
            {'error': 'Войдите, чтобы оставить комментарий'}, status=403)

    if _commenting_muted(request.user):
        return JsonResponse({"error": "Действует мут"}, status=403)

    try:
        body = _json_body(request)
    except JSONBodyTooLarge:
        return _json_too_large()
    if body is None:
        return JsonResponse({'error': 'Неверный формат данных'}, status=400)

    text = _str_field(body, 'text')
    if not text:
        return JsonResponse({'error': 'Комментарий не может быть пустым'},
                            status=400)
    if len(text) > 2000:
        return JsonResponse(
            {'error': 'Комментарий слишком длинный (макс. 2000 символов)'},
            status=400
        )

    limited = ratelimit.hit(request, 'comment')
    if limited:
        return JsonResponse({'error': limited}, status=429)

    if cartoon and cartoon.author_id and UserBlock.objects.filter(
            blocker_id=cartoon.author_id, blocked=request.user).exists():
        return JsonResponse(
            {'error': 'Автор заблокировал вас'}, status=403)

    parent = None
    level = 0
    parent_id = body.get('parent_id')
    if parent_id:
        try:
            parent = Comment.objects.get(
                pk=int(parent_id), cartoon=cartoon, page=page)
            level = parent.level + 1
        except (Comment.DoesNotExist, TypeError, ValueError, OverflowError):
            return JsonResponse({'error': 'Комментарий не найден'}, status=404)

    from .studios import publisher
    from .identity import selected
    studio = publisher(
        request.user, selected(request, body),
        cartoon.author_id if cartoon else None,
        parent.author_id if parent else None, comment=True,
    )
    comment = Comment.objects.create(
        studio=studio,
        cartoon=cartoon,
        page=page,
        author=request.user,
        parent=parent,
        level=level,
        text=text,
    )

    if cartoon:
        notify(
            cartoon.author_id, "comment", request.user,
            cartoon=cartoon, comment=comment,
        )

    if cartoon and request.user == cartoon.author:
        Cartoon.objects.filter(
            pk=cartoon.pk).update(
            author_last_seen_comments=timezone.now())

    data = _serialize_comment(
        comment,
        request,
        current_level=level,
        max_inline_level=level - 1,
        cartoon_author_id=cartoon.author_id if cartoon else None,
        seen_cutoff=_get_seen_cutoff(request, cartoon))
    return JsonResponse(data, status=201)


# ── Страницы конкурсов ─────────────────────────────────────────────────
# Текст каждого конкурса - data/contests/<имя>.html: как news.html, живёт
# вне git (в .gitignore, образец - data/contests/halloween.html.example) и
# правится вручную на сервере. Файл рендерится как шаблон Django, поэтому
# в нём работает {% cartoons 12 34 %} - сетка карточек выбранных мультов.
# Ссылки на конкурсы есть в новостях и последних комментариях.

def page_focus_comment(request, topic):
    focus = request.GET.get("comment", "")
    if re.fullmatch("[0-9]{1,18}", focus):
        return Comment.objects.filter(
            cartoon=None, page=topic, pk=int(focus),
        ).values_list("pk", flat=True).first()


def _contest_file_or_404(slug):
    # slug из <slug:...> в urls.py - только буквы, цифры, "-" и "_",
    # поэтому выйти за пределы data/contests нельзя
    path = os.path.join(settings.BASE_DIR, 'data', 'contests', slug + '.html')
    if not os.path.isfile(path):
        raise Http404('Нет такого конкурса')
    return path


def contest(request, slug):
    with open(_contest_file_or_404(slug), 'r', encoding='utf-8') as f:
        source = f.read()
    theme = (ContestAppearance.objects.filter(slug=slug)
             .values_list('theme', flat=True).first() or 'default')
    content = engines['django'].from_string(
        '{% load cartoon_tags %}' + source).render(
            {'page_theme': theme}, request)
    # Заголовок вкладки - первый <h1> файла
    h1 = re.search(r'<h1[^>]*>(.*?)</h1>', source, re.S | re.I)
    title = strip_tags(h1.group(1)).strip() if h1 else ''
    return render(request, 'cartoons/contest.html', {
        "focus_comment": page_focus_comment(request, slug),
        'contest_slug': slug,
        'page_theme': theme,
        'contest_title': title or 'Конкурс',
        'contest_content': content,
        'comment_sort': _get_comment_sort(request),
        'my_profile_url': (
            _profile_url(request.user)
            if request.user.is_authenticated else None),
    })


@require_POST
def update_contest_theme(request, slug):
    if not (request.user.is_authenticated and request.user.is_active
            and request.user.is_superuser):
        return HttpResponseForbidden()
    _contest_file_or_404(slug)
    theme = request.POST.get('theme')
    if theme not in ('default', 'scary'):
        return HttpResponseForbidden('Недопустимая тема конкурса')
    ContestAppearance.objects.update_or_create(
        slug=slug, defaults={'theme': theme})
    logger.info('Contest theme updated by user %s: %s = %s',
                request.user.pk, slug, theme)
    return redirect('contest', slug=slug)


@require_GET
def get_page_comments(request, slug):
    _contest_file_or_404(slug)
    return _top_level_comments_response(
        request, Comment.objects.filter(cartoon=None, page=slug),
        cartoon_author_id=None, seen_cutoff=None)


@require_POST
def add_page_comment(request, slug):
    _contest_file_or_404(slug)  # комментировать можно только существующий
    return _create_comment(request, page=slug)


@require_POST
def mark_comments_seen(request, pk):
    """Вызывается (через navigator.sendBeacon), когда автор мульта
    уходит со страницы мульта - сбрасывает author_last_seen_comments,
    чтобы бейджи непрочитанных ответов и счётчик "новых комментариев"
    на личной странице начинали считать заново от этого момента, а
    не раньше."""
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'login_required'}, status=401)
    updated = Cartoon.objects.filter(
        pk=pk, author=request.user, is_draft=False
    ).update(author_last_seen_comments=timezone.now())
    if not updated:
        return JsonResponse({'error': 'forbidden'}, status=403)
    return JsonResponse({'ok': True})


@require_POST
def pin_comment(request, comment_pk):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'login_required'}, status=401)
    comment = get_object_or_404(
        Comment.objects.exclude(cartoon__is_draft=True)
        .select_related('cartoon'),
        pk=comment_pk)
    if comment.cartoon is None:
        allowed = request.user.is_staff  # страница - закрепляют админы
    else:
        allowed = comment.cartoon.author == request.user
    if not allowed:
        return JsonResponse({'error': 'forbidden'}, status=403)
    comment.is_pinned = not comment.is_pinned
    comment.save(update_fields=['is_pinned'])
    return JsonResponse({'pinned': comment.is_pinned})


@require_GET
def get_comment_descendants_count(request, comment_pk):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'login_required'}, status=401)
    if not request.user.is_staff:
        return JsonResponse({'error': 'forbidden'}, status=403)
    get_object_or_404(
        Comment.objects.exclude(cartoon__is_draft=True), pk=comment_pk,
    )
    return JsonResponse({'count': _count_descendant_comments(comment_pk)})


@require_POST
def delete_comment(request, comment_pk):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'login_required'}, status=401)
    if not request.user.is_staff:
        return JsonResponse({'error': 'forbidden'}, status=403)
    comment = get_object_or_404(
        Comment.objects.exclude(cartoon__is_draft=True), pk=comment_pk,
    )
    if not two_factor.action_allowed(request):
        return two_factor.denied()
    comment.delete()
    return JsonResponse({'ok': True})


@require_POST
@transaction.atomic
def delete_own_comment(request, comment_pk):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'login_required'}, status=401)
    comment = get_object_or_404(
        Comment.objects.exclude(cartoon__is_draft=True)
        .select_related('cartoon'), pk=comment_pk)
    is_cartoon_author = (
        comment.cartoon is not None and comment.cartoon.author == request.user)
    if comment.author != request.user and not is_cartoon_author:
        return JsonResponse({'error': 'forbidden'}, status=403)
    if comment.is_deleted:
        return JsonResponse({'error': 'Комментарий уже удалён'}, status=400)
    if not two_factor.action_allowed(request):
        return two_factor.denied()
    # Не удаляем саму запись - иначе пропали бы ответы под ней
    # (Comment.parent -> on_delete=CASCADE). Просто прячем текст и
    # авторство, оставляя лайки/закреп/ответы рабочими.
    comment.text = ''
    comment.is_deleted = True
    comment.save(update_fields=['text', 'is_deleted'])
    record_security("comment_deleted", target="comment", pk=comment.pk)
    return JsonResponse({'ok': True})


@require_POST
@transaction.atomic
def edit_comment(request, comment_pk):
    if request.user.is_authenticated and _commenting_muted(request.user):
        return JsonResponse({"error": "Действует мут"}, status=403)
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'login_required'}, status=401)
    comment = get_object_or_404(
        Comment.objects.exclude(cartoon__is_draft=True), pk=comment_pk,
    )
    if comment.author != request.user:
        return JsonResponse({'error': 'forbidden'}, status=403)
    if comment.is_deleted:
        return JsonResponse({'error': 'Комментарий удалён'}, status=400)
    try:
        body = _json_body(request)
    except JSONBodyTooLarge:
        return _json_too_large()
    if body is None:
        return JsonResponse({'error': 'Неверный формат данных'}, status=400)
    text = _str_field(body, 'text')
    if not text:
        return JsonResponse(
            {'error': 'Комментарий не может быть пустым'}, status=400)
    if len(text) > 2000:
        return JsonResponse(
            {'error': 'Слишком длинный (макс. 2000 символов)'}, status=400)
    comment.text = text
    comment.is_edited = True
    comment.save(update_fields=['text', 'is_edited'])
    return JsonResponse({'ok': True, 'text': text})


@require_POST
def toggle_comment_like(request, comment_pk):
    if request.studio:
        return JsonResponse({"error": "Лайки только личные"}, status=403)
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'login_required'}, status=401)

    limited = ratelimit.hit(request, 'like')
    if limited:
        return JsonResponse({'error': limited}, status=429)

    comment = get_object_or_404(
        Comment.objects.exclude(cartoon__is_draft=True), pk=comment_pk,
    )
    like, created = CommentLike.objects.get_or_create(
        comment=comment, user=request.user
    )
    if not created:
        like.delete()
        liked = False
        Comment.objects.filter(
            pk=comment_pk).update(
            likes_count=F('likes_count') - 1)
    else:
        liked = True
        Comment.objects.filter(
            pk=comment_pk).update(
            likes_count=F('likes_count') + 1)

    comment.refresh_from_db(fields=['likes_count'])
    return JsonResponse({'liked': liked, 'count': comment.likes_count})


@require_POST
def set_comment_sort(request):
    try:
        body = _json_body(request, limit=1024)
    except JSONBodyTooLarge:
        return _json_too_large()
    if body is None:
        return JsonResponse({'error': 'Неверный формат данных'}, status=400)

    sort = body.get('sort', 'popular')
    if sort not in ('popular', 'newest'):
        return JsonResponse({'error': 'Неверное значение'}, status=400)

    response = JsonResponse({'sort': sort})
    if request.user.is_authenticated:
        pref, _ = UserPreference.objects.get_or_create(user=request.user)
        pref.comment_sort = sort
        pref.save(update_fields=['comment_sort'])
    else:
        _set_signed_cookie(
            response, GUEST_SORT_COOKIE, sort, "comment-sort", request)

    return response


def _is_background_save(request):
    """Редактор сохраняет мульт фоновым запросом (XMLHttpRequest), без
    ухода со страницы - ему отвечаем JSON, а не страницей."""
    return request.headers.get('X-Requested-With') == 'XMLHttpRequest'


def _editor_context(request):
    pref = getattr(request.user, "preference", None)
    local = request.META.get("runlocal")
    component = settings.BASE_DIR / "components/AnimateFX/web/animate-fx.js"
    return {
        "daily_theme": daily_themes.current(),
        "page_theme": pref.effective_theme if pref else "default",
        "afx_component": (
            bool(isinstance(local, dict) and local.get("local_afx"))
            or component.is_file()
        ),
        "file_extensions": EXTENSIONS,
    }


def _editor_error(request, cartoon, message, status=400):
    """Ошибка сохранения мульта. Фоновому сохранению - JSON: редактор
    покажет сообщение, а нарисованное останется на месте. Обычной
    отправке формы - страница редактора с ошибкой, как раньше."""
    if _is_background_save(request):
        return JsonResponse({'error': message}, status=status)
    return _render_editor(
        request, cartoon, error=message, status=429 if status == 429 else 200,
    )


def editor(request, pk=None):
    if pk:
        cartoon = get_object_or_404(Cartoon, pk=pk)
        if cartoon.author != request.user:
            if request.method == 'POST' and _is_background_save(request):
                return JsonResponse(
                    {'error': 'Это не ваш мульт'}, status=403)
            return redirect('index')
        if cartoon.used_as_avatar.exists():
            if request.method == 'POST' and _is_background_save(request):
                return JsonResponse(
                    {'error': 'Мульт стоит аватаром - его нельзя менять'},
                    status=403)
            return redirect('detail', pk=pk)
    else:
        cartoon = None

    # Продолжение чужого/своего мульта: GET .../new/?continue=<pk> -
    # открывает редактор с кадрами исходного мульта, предзагруженными
    # для продолжения. Черновики продолжает только автор. Не меняет
    # исходный мульт - это создание нового мульта, а не его правка.
    continuation_source = None
    if not pk and request.method == 'GET':
        try:
            continuation_source = Cartoon.objects.get(
                pk=int(request.GET.get('continue', 0)))
        except (Cartoon.DoesNotExist, ValueError, TypeError):
            continuation_source = None
        if (continuation_source and continuation_source.is_draft
                and (not request.user.is_authenticated
                     or continuation_source.author_id != request.user.pk)):
            return HttpResponseForbidden()
        if continuation_source and not continuation_source.frame_count:
            continuation_source = None

    if request.method == 'POST':
        limited = ratelimit.hit(request, 'cartoon_save')
        if limited:
            return _editor_error(request, cartoon, limited, status=429)
        draft = request.POST.get("is_draft")
        if draft not in (None, "0", "1"):
            return HttpResponse(status=400)
        if draft == "1" and not request.user.is_authenticated:
            return HttpResponseForbidden()
        save_started = time.monotonic()
        title = request.POST.get("title", "").strip()[:100]
        fps_str = request.POST.get('fps', '10')
        frames_json = request.POST.get('frames')
        upload = request.FILES.get("frames_file")
        if upload is not None:
            limit = getattr(settings, "CARTOON_MAX_BYTES", 100 * 1024 * 1024)
            if upload.size > limit:
                return _editor_error(
                    request, cartoon,
                    "Мульт слишком большой", 413,
                )
            try:
                if request.POST.get("encoding") == "gzip":
                    with gzip.GzipFile(fileobj=upload) as stream:
                        raw = stream.read(limit + 1)
                else:
                    raw = upload.read(limit + 1)
                if len(raw) > limit:
                    return _editor_error(
                        request, cartoon,
                        "Мульт слишком большой", 413,
                    )
                frames_json = raw.decode("ascii")
                del raw
            except (OSError, EOFError, UnicodeError, zlib.error):
                return _editor_error(
                    request, cartoon,
                    "Повреждены данные кадров",
                )
            logger.info("Загрузка мульта: %d байт, после распаковки %d",
                        upload.size, len(frames_json))
        try:
            soundtrack = sound.read_upload(request)
        except ValueError:
            return _editor_error(request, cartoon, "Неверные данные звука")
        tags_json = request.POST.get('tags', '[]')
        description = request.POST.get('description', '')[:1000]
        # Фоны кадров (JSON-список). Нет поля или мусор - None: у правки
        # останутся прежние фоны, у нового мульта - белые, как у всех
        # мультов до появления фонов.
        try:
            raw_backgrounds = json.loads(
                request.POST.get('frame_backgrounds', ''))
        except (ValueError, RecursionError):
            raw_backgrounds = None

        errors = []
        if not title:
            errors.append("Введите название мульта")
        try:
            fps = int(fps_str)
            if fps < 1 or fps > 30:
                raise ValueError
        except (ValueError, TypeError):
            errors.append("FPS должен быть целым числом от 1 до 30")
        if errors:
            return _editor_error(request, cartoon, "\n".join(errors))

        # Преобразуем теги из JSON и валидируем содержимое
        try:
            tags = json.loads(tags_json)
        except (ValueError, RecursionError):
            tags = []
        tags = _clean_tags(tags)

        batch = None
        if "frame_plan" in request.POST:
            if cartoon and (
                request.POST.get("revision") != cartoon.updated_at.isoformat()
            ):
                return _editor_error(
                    request, cartoon,
                    "Мульт изменился. Откройте свежую версию "
                    "в другой вкладке.",
                    409,
                )
            try:
                batch, frames_data, size = frame_uploads.assemble(
                    request, cartoon,
                )
            except ValueError as exc:
                return _editor_error(request, cartoon, str(exc))
        else:
            if not frames_json:
                return _editor_error(request, cartoon, "Не получены кадры")
            size = len(frames_json)
            try:
                frames_data = json.loads(frames_json)
            except (ValueError, RecursionError):
                frames_data = None

        if isinstance(frames_data, list) and len(frames_data) > 5000:
            return _editor_error(
                request, cartoon,
                'Слишком много кадров. Максимум 5000 кадров.')

        # Каждый кадр - настоящий PNG не больше холста (см. validate_frames):
        # кадры выводятся на страницы, а сервер их распаковывает.
        frames_error = validate_frames(
            list(dict.fromkeys(frames_data)) if batch else frames_data
        )
        if frames_error:
            return _editor_error(request, cartoon, frames_error)

        if cartoon:
            cartoon.title = title
            cartoon.fps = fps
            cartoon.frames_data = frames_data
            cartoon.tags = tags
            cartoon.description = description
            if raw_backgrounds is None:
                raw_backgrounds = cartoon.frame_backgrounds
        else:
            # continuation_of проставляется только при первом
            # создании мульта, не при последующем редактировании -
            # его нельзя ни добавить, ни снять задним числом через
            # обычную форму правки.
            continuation_of_id = None
            raw_continuation_of = request.POST.get(
                'continuation_of', '').strip()
            if raw_continuation_of.isdigit():
                continuation_of_id = Cartoon.objects.filter(
                    pk=raw_continuation_of).values_list(
                    'pk', flat=True).first()
            cartoon = Cartoon(
                title=title,
                author=request.user if request.user.is_authenticated else None,
                fps=fps,
                frames_data=frames_data,
                tags=tags,
                description=description,
                continuation_of_id=continuation_of_id,
            )
        try:
            cartoon.layers = layers.read(request, frames_data, cartoon.layers)
        except ValueError:
            return _editor_error(request, cartoon, "Неверные данные слоёв")
        cartoon.frame_backgrounds = normalize_frame_backgrounds(
            raw_backgrounds, len(frames_data))
        backgrounds = cartoon.frame_backgrounds

        if cartoon.continuation_of_id:
            # В превью продолжения - последние 50 кадров (то новое,
            # что дорисовали), а не первые 50, как у обычных мультов.
            gif_content = create_gif_from_frames(
                frames_data[-50:], fps, backgrounds=backgrounds[-50:])
        else:
            gif_content = create_gif_from_frames(
                frames_data, fps, max_frames=50, backgrounds=backgrounds)
        old_names = paths(cartoon) if cartoon.preview else []
        old_name = cartoon.preview.name
        storage = cartoon.preview.storage
        with transaction.atomic():
            if batch:
                locked = (
                    frame_uploads.active(request).select_for_update().first()
                )
                if not locked:
                    return _editor_error(
                        request, cartoon,
                        "Загрузка завершена или истекла", 409,
                    )
            if pk:
                current = Cartoon.objects.select_for_update().filter(
                    pk=pk, author=request.user,
                ).first()
                if (not current or current.used_as_avatar.exists()
                        or current.updated_at != cartoon.updated_at):
                    return _editor_error(
                        request, cartoon, "Мульт изменился", 409)
                cartoon.in_album = current.in_album
                cartoon.sound_paid = current.sound_paid
                if (len(frames_data) < 10
                        and daily_themes.active_entry(current)):
                    return _editor_error(
                        request, cartoon,
                        "Для темы дня нужно не менее 10 кадров.", 400,
                    )
            elif cartoon.continuation_of_id:
                parents = Cartoon.objects.select_for_update()
                if not parents.continuable_by(request.user).filter(
                    pk=cartoon.continuation_of_id,
                ).exists():
                    return HttpResponseForbidden()
            if draft is not None:
                cartoon.is_draft = draft == "1"
            if not cartoon.is_draft and (not pk or current.is_draft):
                from .studios import publisher
                from .identity import selected
                cartoon.studio = publisher(
                    request.user, selected(request, request.POST),
                )
            if pk and current.is_draft and not cartoon.is_draft:
                cartoon.created_at = timezone.now()
            sound_entry = None
            if soundtrack is not None:
                from .leaves import settle_sound, sound_error
                sound_entry = settle_sound(cartoon, soundtrack[0])
                if sound_entry is False:
                    return _editor_error(
                        request, cartoon,
                        sound_error(request.user), 402)
            if batch:
                locked.delete()
            cartoon.preview.save(
                f"cartoon_{cartoon.pk or 'new'}.gif", gif_content, save=False,
            )
            if soundtrack is not None:
                cartoon.sound = soundtrack[0]
            cartoon.save()
            if cartoon.studio_id and (not pk or current.is_draft):
                from .studios import published
                published(cartoon)
            if sound_entry:
                sound_entry.cartoon = cartoon
                sound_entry.save(update_fields=["cartoon"])
            if soundtrack is not None:
                sound.store(cartoon, soundtrack[1])
            saved = Cartoon.objects.get(pk=cartoon.pk)
            stored = (saved.frames_data, saved.frame_backgrounds, saved.fps,
                      saved.title, saved.description, saved.tags)
            if stored != (
                frames_data, backgrounds, fps, title, description, tags,
            ):
                transaction.set_rollback(True)
                if cartoon.preview.name and cartoon.preview.name != old_name:
                    storage.delete(cartoon.preview.name)
                logger.error(
                    "Ошибка проверки сохранения мульта %s", cartoon.pk,
                )
                return _editor_error(
                    request, cartoon,
                    "Сайт не подтвердил сохранение", 500,
                )
            del stored
        transaction.on_commit(lambda: build_previews(saved), robust=True)
        if old_name and old_name != cartoon.preview.name:
            for name in old_names:
                transaction.on_commit(
                    lambda key=name: storage.delete(key), robust=True,
                )
            transaction.on_commit(
                lambda: storage.delete(old_name), robust=True,
            )

        elapsed = time.monotonic() - save_started
        if elapsed > SLOW_SAVE_SECONDS:
            logger.warning(
                'Медленное сохранение мульта %s: %.1f с, кадров %d, '
                'тело запроса %.1f МБ', cartoon.pk, elapsed, len(frames_data),
                size / 1024 / 1024)

        if _is_background_save(request):
            result = {"redirect_url": reverse("detail", args=[cartoon.pk])}
            if upload is not None or batch:
                result["verified_frames"] = len(frames_data)
                if request.user.is_authenticated:
                    result["revision"] = saved.updated_at.isoformat()
                    result["publishedSound"] = bool(saved.sound)
                    result["edit_url"] = reverse(
                        "editor_edit", args=[saved.pk],
                    )
            return JsonResponse(result)
        return redirect('detail', pk=cartoon.pk)

    return _render_editor(request, cartoon, continuation_source)


def _render_editor(
    request, cartoon, continuation_source=None, error=None, status=200,
):
    context = _editor_context(request)
    context["cartoon"] = cartoon
    origin = cartoon or continuation_source
    if continuation_source:
        context["continuation_of"] = continuation_source.pk
        context["continuation_of_title"] = continuation_source.title

    if context["afx_component"]:
        project = cartoon.pk if cartoon else "new"
        parent = context.get("continuation_of", 0)
        context["afx_config"] = {
            "owner": str(request.user.pk or "guest"),
            "project": f"{project}/{parent}",
            "continuation": context.get("continuation_of"),
            # Only edits may reuse the original frame rows on publication.
            "revision": cartoon.updated_at.isoformat() if cartoon else "",
            "publishedSound": bool(cartoon and cartoon.sound),
            "source": (
                _frame_source(origin) if origin and origin.frame_count
                else None
            ),
            "metadata": {
                "title": cartoon.title,
                "description": cartoon.description,
                "tags": cartoon.tags,
            } if cartoon else {},
            "hasLayers": bool(origin and origin.layers),
        }
        recovery = request.session.get("editor_draft_recovery", {})
        if (
            request.user.is_authenticated and not cartoon
            and request.GET.get("recover") == "1"
            and recovery.get("user") == request.user.pk
            and recovery.get("parent") == parent
        ):
            context["afx_config"]["recover"] = recovery["draft"]
    else:
        # The pinned editor still consumes the original inline arrays.
        if origin and origin.frame_count:
            context["frames"] = origin.frames_data
            colors = origin.frame_backgrounds_full()
        else:
            scary = context["page_theme"] == "scary"
            colors = [BACKGROUND_BLACK if scary else BACKGROUND_WHITE]
        context["frame_backgrounds"] = colors
        context["initial_ink"] = (
            BACKGROUND_WHITE if colors[0] == BACKGROUND_BLACK
            else BACKGROUND_BLACK
        )

    context["error"] = error
    return render(request, "cartoons/editor.html", context, status=status)


class RateLimitedPasswordResetView(PasswordResetView):
    """Стандартный сброс пароля Django + лимит: иначе через форму
    можно было бы без конца слать письма на чужой адрес."""

    def form_valid(self, form):
        limited = ratelimit.hit(self.request, 'password_reset')
        if limited:
            form.add_error(None, limited)
            return self.form_invalid(form)
        return super().form_valid(form)


def _registration_editor_return(request):
    if request.GET.get("editor") != "1":
        return None
    parent = request.GET.get("continue", "0")
    if not re.fullmatch(r"[0-9]{1,18}", parent):
        return None
    draft_id = request.GET.get("draft", "")
    version = request.GET.get("version", "")
    draft = None
    if (
        0 < len(draft_id) <= 512
        and 0 < len(version) <= 512
    ):
        draft = {"owner": "guest", "id": draft_id, "version": version}
    return {"parent": int(parent), "draft": draft}


def register(request):
    if request.method == 'POST':
        form = CustomUserCreationForm(request.POST, request=request)
        if form.is_valid():
            try:
                with transaction.atomic():
                    user = form.save(commit=False)
                    user.is_active = False
                    user.save()
                    UserPreference.objects.create(user=user)
                    send_verification_email(user)
                request.session["pending_user_id"] = user.id
                editor_return = _registration_editor_return(request)
                if editor_return:
                    request.session["pending_editor_return"] = {
                        **editor_return, "user": user.pk,
                    }
                else:
                    request.session.pop("pending_editor_return", None)
                cartoon_id = request.GET.get("download", "")
                if not editor_return and re.fullmatch(
                    r"[0-9]{1,18}", cartoon_id
                ):
                    request.session["pending_cartoon_return"] = {
                        "cartoon": int(cartoon_id), "user": user.pk,
                    }
                else:
                    request.session.pop("pending_cartoon_return", None)
                return redirect("verification_sent")
            except Exception:
                form.add_error(
                    None,
                    'Не удалось отправить письмо подтверждения. '
                    'Попробуйте позже.')
    else:
        form = CustomUserCreationForm()
    return render(request, 'registration/register.html', {'form': form})


@login_required
@require_POST
@csrf_protect
def set_album(request, pk):
    value = request.POST.get("in_album")
    if value not in ("0", "1"):
        return JsonResponse({"error": "invalid_album_state"}, status=400)
    if not Cartoon.objects.filter(
        pk=pk, author=request.user, studio=None,
    ).update(
        in_album=value == "1",
    ):
        raise Http404
    if request.headers.get("Accept") == "application/json":
        return JsonResponse({"in_album": value == "1"})
    return redirect("detail", pk=pk)


def user_profile(request, username):
    limited = ratelimit.hit(request, 'profile_read')
    if limited:
        return HttpResponse(limited, status=429)
    profile_user = get_object_or_404(User, username=username)
    pref, _ = UserPreference.objects.get_or_create(user=profile_user)
    tab = request.GET.get('tab', 'album')
    if tab == "all" and request.user != profile_user:
        raise Http404
    if tab not in (
        "subscriptions", "all", "album", "comments", "liked", "favorites",
    ):
        tab = 'album'

    total_cartoons = Cartoon.objects.filter(
        author=profile_user, studio=None,
    ).count()

    user_note = ''
    if request.user.is_authenticated and request.user != profile_user:
        try:
            note_obj = UserNote.objects.get(
                author=request.user, about=profile_user)
            user_note = note_obj.text
        except UserNote.DoesNotExist:
            pass

    is_own_profile = request.user == profile_user

    can_block = (
        request.user.is_authenticated
        and not is_own_profile
        and not profile_user.is_staff)
    is_blocked = (
        can_block
        and UserBlock.objects.filter(
            blocker=request.user, blocked=profile_user).exists())

    context = {
        'profile_user': profile_user,
        'page_theme': pref.effective_theme,
        'profile_preference': pref,
        'profile_display_name': _display_name(profile_user),
        'profile_description': pref.description,
        'active_tab': tab,
        'user_note': user_note,
        'is_own_profile': is_own_profile,
        'total_cartoons': total_cartoons,
        'profile_avatar_url': _get_user_avatar_url(profile_user),
        'avatar_link_url': _avatar_link_url(profile_user),
        'can_block': can_block,
        'is_blocked': is_blocked,
        'block_url': (
            reverse('toggle_block_user', args=[profile_user.username])
            if can_block else None),
    }

    context.update(subscriptions.profile(request, profile_user, tab))
    if request.studio:
        from .studio_mail import authorized
        context["studio_contact"] = (
            authorized(request.studio, request.user)
            and request.studio.seat_set.filter(
                user=profile_user, state="member",
            ).exists()
        )
        context["profile_action"] = None
    if request.studio and request.studio.can_follow:
        context["profile_action"] = (
            "unsubscribe" if request.studio.subscriptions.filter(
                pk=profile_user.pk).exists() else "subscribe"
        )
    if tab in ("album", "all"):
        works = Cartoon.objects.filter(author=profile_user, studio=None)
        if tab == "album":
            works = works.filter(in_album=True)
        sort = request.GET.get('sort', 'new')
        if sort not in SORT_LABELS:
            sort = 'new'

        if sort == 'popular':
            cartoon_list = works.annotate(
                like_count=Count('likes', distinct=True),
                unique_views_count=Count('unique_views', distinct=True),
            ).order_by('-is_pinned', '-like_count', '-created_at')
        elif sort == 'trending':
            week_ago = timezone.now() - timedelta(days=7)
            cartoon_list = works.annotate(
                recent_likes=Count(
                    'likes',
                    filter=Q(
                        likes__created_at__gte=week_ago),
                    distinct=True),
                unique_views_count=Count('unique_views', distinct=True),
            ).order_by('-is_pinned', '-recent_likes', '-created_at')
        elif sort == 'trending_24h':
            day_ago = timezone.now() - timedelta(hours=24)
            cartoon_list = works.annotate(
                recent_likes=Count(
                    'likes',
                    filter=Q(
                        likes__created_at__gte=day_ago),
                    distinct=True),
                unique_views_count=Count('unique_views', distinct=True),
            ).order_by('-is_pinned', '-recent_likes', '-created_at')
        else:
            cartoon_list = works.annotate(
                unique_views_count=Count('unique_views', distinct=True),
            ).order_by('-is_pinned', '-created_at')

        if is_own_profile:
            cartoon_list = cartoon_list.annotate(
                new_comments_count=Count(
                    'comments',
                    filter=(
                        Q(comments__created_at__gt=F(
                            'author_last_seen_comments')) |
                        Q(author_last_seen_comments__isnull=True)
                    ),
                    distinct=True,
                )
            )

        paginator = Paginator(cartoon_list.select_related('daily_entry'), 12)
        cartoons = paginator.get_page(request.GET.get('page'))
        context.update({
            'cartoons': cartoons,
            'current_sort': sort,
            'sort_label': SORT_LABELS[sort],
        })

    elif tab == 'liked':
        liked_list = Cartoon.objects.visible().filter(
            is_draft=False,
            likes__user=profile_user
        ).annotate(
            unique_views_count=Count('unique_views', distinct=True),
        ).order_by('-likes__created_at')
        paginator = Paginator(liked_list.select_related('daily_entry'), 12)
        context['cartoons'] = paginator.get_page(request.GET.get('page'))

    elif tab == 'favorites':
        fav_list = Cartoon.objects.visible().filter(
            is_draft=False,
            favorited_by__user=profile_user
        ).annotate(
            unique_views_count=Count('unique_views', distinct=True),
        ).order_by('-favorited_by__created_at')
        paginator = Paginator(fav_list.select_related('daily_entry'), 12)
        context['cartoons'] = paginator.get_page(request.GET.get('page'))

    context["shared"] = Cartoon.objects.discoverable().filter(
        credit__user=profile_user, credit__confirmed=True,
    )
    return render(request, 'cartoons/user_profile.html', context)


@require_POST
def save_user_note(request, username):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'login_required'}, status=401)

    about_user = get_object_or_404(User, username=username)
    if request.user == about_user:
        return JsonResponse({'error': 'forbidden'}, status=400)

    try:
        body = _json_body(request)
    except JSONBodyTooLarge:
        return _json_too_large()
    if body is None:
        return JsonResponse({'error': 'Неверный формат данных'}, status=400)

    text = body.get('text', '')
    if not isinstance(text, str):
        return JsonResponse({'error': 'Неверный формат данных'}, status=400)
    text = text[:256]
    if text:
        UserNote.objects.update_or_create(
            author=request.user, about=about_user,
            defaults={'text': text}
        )
    else:
        UserNote.objects.filter(author=request.user, about=about_user).delete()

    return JsonResponse({'ok': True})


@require_POST
@transaction.atomic
def toggle_favorite(request, pk):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'login_required'}, status=401)

    cartoon = get_object_or_404(
        Cartoon.objects.select_for_update(), pk=pk, is_draft=False,
    )
    if request.studio:
        from .identity import locked
        favorites = locked(request).favorites
        exists = favorites.filter(pk=pk).exists()
        if exists:
            favorites.remove(cartoon)
        else:
            favorites.add(cartoon)
        return JsonResponse({"favorited": not exists})
    fav, created = Favorite.objects.get_or_create(
        user=request.user, cartoon=cartoon)
    if not created:
        fav.delete()
        favorited = False
    else:
        favorited = True

    return JsonResponse({'favorited': favorited})


def _latest_comments(user):
    from wiki.models import Page

    directory = Path(settings.BASE_DIR) / "data" / "contests"
    contests = [
        path.stem for path in directory.glob("*.html")
        if re.fullmatch(r"[a-zA-Z0-9_-]+", path.stem) and path.is_file()
    ]
    pages = Page.objects.filter(deleted=False, live__isnull=False)
    topics = pages.annotate(
        key=Concat(Value("wiki:"), Cast("pk", CharField())),
    ).values("key")
    comments = list(
        Comment.objects.filter(is_deleted=False)
        .filter(
            Q(cartoon__is_draft=False) | Q(page__in=contests)
            | Q(page__in=topics)
        )
        .exclude(cartoon__author_id__in=Mute.active().values("user_id"))
        .select_related("author", "author__preference", "cartoon")
        .order_by("-created_at", "-pk")[:10]
    )
    if not comments:
        return []
    wiki_ids = [
        int(c.page[5:]) for c in comments
        if not c.cartoon_id and c.page.startswith("wiki:")
    ]
    wiki_pages = pages.in_bulk(wiki_ids)
    items = []
    default = _get_user_avatar_url(None)
    for c in comments:
        place = _comment_place(c, wiki_pages)
        items.append({
            "id": c.pk,
            "author": c.display_author(),
            "badge": (c.studio.badge_value if c.studio_id
                      else _profile_badge(c.author)),
            "profile": (c.studio.profile_url if c.studio_id else
                        _profile_url(c.author) if c.author else None),
            "avatar": (c.studio.avatar_url if c.studio_id else
                       _get_user_avatar_url(c.author, default)),
            "avatar_link": (c.studio.profile_url if c.studio_id else
                            _avatar_link_url(c.author)),
            "date": c.created_at.strftime("%d.%m.%Y %H:%M"),
            "title": place["cartoon_title"],
            "url": f"{place['cartoon_url']}?comment={c.pk}",
            "text": c.text,
            "likes": c.likes_count,
        })

    if user.is_authenticated and items:
        liked = set(CommentLike.objects.filter(
            user=user, comment_id__in=[item["id"] for item in items],
        ).values_list("comment_id", flat=True))
        for item in items:
            item["liked"] = item["id"] in liked
    return items


def _comment_place(comment, wiki_pages=None):
    """Где оставлен комментарий - для списка в профиле: мульт или
    страница конкурса (ключи прежние, cartoon_*, их читает JS профиля)."""
    if comment.cartoon_id is None:
        if comment.page.startswith("wiki:"):
            from wiki.models import Page

            pk = int(comment.page[5:])
            if wiki_pages is None:
                page = Page.objects.filter(pk=pk, deleted=False).first()
            else:
                page = wiki_pages.get(pk)
            return {
                "cartoon_title": page.title if page else "Вики",
                "cartoon_url": page.url() if page else reverse("wiki:index"),
            }
        return {
            'cartoon_title': 'Конкурс «%s»' % comment.page,
            'cartoon_url': reverse('contest', args=[comment.page]),
        }
    return {
        'cartoon_title': comment.cartoon.title,
        'cartoon_url': reverse('detail', args=[comment.cartoon_id]),
    }


@require_GET
def get_user_profile_comments(request, username):
    profile_user = get_object_or_404(User, username=username)

    comment_type = request.GET.get('type', 'user')
    if comment_type not in ('user', 'cartoon'):
        comment_type = 'user'
    sort = request.GET.get('sort', 'newest')
    page = _int_param(request, 'page', 1, minimum=1)
    per_page = 10

    if comment_type == 'cartoon':
        base_filter = Comment.objects.exclude(cartoon__is_draft=True).filter(
            cartoon__author=profile_user, cartoon__studio=None,
            is_deleted=False)
        related = ('author', 'author__preference', 'cartoon')
    else:
        base_filter = Comment.objects.exclude(cartoon__is_draft=True).filter(
            author=profile_user, studio=None, is_deleted=False,
        ).exclude(cartoon__author_id__in=Mute.active().values("user_id"))
        related = ('author', 'author__preference', 'cartoon')

    total = base_filter.count()
    start = (page - 1) * per_page
    end = start + per_page

    if sort == 'popular':
        page_qs = list(
            base_filter.select_related(*related)
            .order_by('-likes_count', '-created_at')[start:end]
        )
    else:
        ids = list(base_filter.order_by(
            '-created_at').values_list('id', flat=True)[start:end])
        page_qs = list(
            Comment.objects.filter(id__in=ids)
            .select_related(*related)
            .order_by('-created_at')
        )

    comment_ids = [c.id for c in page_qs]
    if request.user.is_authenticated:
        liked_ids = set(
            CommentLike.objects.filter(
                comment_id__in=comment_ids, user=request.user)
            .values_list('comment_id', flat=True)
        )
    else:
        liked_ids = set()

    if comment_type == 'user':
        author_url = _profile_url(profile_user)
        avatar_url = _get_user_avatar_url(profile_user)
        avatar_link_url = _avatar_link_url(profile_user)

    data = []
    for c in page_qs:
        user_liked = c.id in liked_ids

        if c.studio_id:
            author_url = avatar_link_url = c.studio.profile_url
            avatar_url = c.studio.avatar_url
        elif comment_type == "cartoon":
            author_url = _profile_url(c.author) if c.author else None
            avatar_url = _get_user_avatar_url(c.author)
            avatar_link_url = _avatar_link_url(c.author)

        data.append({
            'id': c.id,
            'author': c.display_author(),
            'author_badge': (
                c.studio.badge_value if c.studio_id
                else _profile_badge(c.author)
            ),
            'author_url': author_url,
            'avatar_url': avatar_url,
            'avatar_link_url': avatar_link_url,
            'text': c.text,
            'created_at': c.created_at.strftime('%d.%m.%Y %H:%M'),
            'likes_count': c.likes_count,
            'user_liked': user_liked,
            **_comment_place(c),
        })

    return JsonResponse({
        'comments': data,
        'has_next': end < total,
        'total': total,
    })


@require_POST
def set_as_avatar(request, pk):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'login_required'}, status=401)

    limited = ratelimit.hit(request, 'avatar')
    if limited:
        return JsonResponse({'error': limited}, status=429)

    cartoon = get_object_or_404(Cartoon, pk=pk)

    if cartoon.studio_id or cartoon.author != request.user:
        return JsonResponse({'error': 'forbidden'}, status=403)

    fc = _frames_count(cartoon)
    if not (1 <= fc <= 10):
        return JsonResponse(
            {'error': 'Мульт должен иметь от 1 до 10 кадров'}, status=400
        )

    if not cartoon.preview:
        return JsonResponse({'error': 'У мульта нет превью'}, status=400)

    try:
        body = _json_body(request) or {}
    except JSONBodyTooLarge:
        return _json_too_large()

    try:
        avatar_content = _build_avatar_gif(cartoon, body)
    except Exception:
        logger.exception(
            "Не удалось собрать аватар из мульта %s", cartoon.pk)
        return JsonResponse(
            {'error': 'Не удалось создать аватар'}, status=500)

    pref, _ = UserPreference.objects.get_or_create(user=request.user)
    if pref.avatar_gif:
        pref.avatar_gif.delete(save=False)
    pref.avatar = cartoon
    pref.avatar_gif.save(
        f'avatar_{request.user.id}.gif',
        avatar_content,
        save=False)
    pref.save(update_fields=['avatar', 'avatar_gif'])

    return JsonResponse({
        'ok': True,
        'avatar_url': pref.avatar_gif.url,
    })


@require_POST
def delete_avatar(request):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'login_required'}, status=401)

    pref, _ = UserPreference.objects.get_or_create(user=request.user)
    if pref.avatar_gif:
        pref.avatar_gif.delete(save=False)
    pref.avatar = None
    pref.save(update_fields=['avatar', 'avatar_gif'])

    return JsonResponse(
        {'ok': True, 'avatar_url': _get_user_avatar_url(request.user)})


def _extract_cartoon_pk_from_link(link):
    """Достаёт pk мульта из вставленной админом строки - полной
    ссылки на страницу мульта, голого пути или просто числа.
    Возвращает None (а не выбрасывает исключение) для всего
    нераспознанного, чтобы вызывающий код мог показать понятную
    ошибку "битая ссылка" вместо 500-й."""
    link = (link or '').strip()
    if not link:
        return None
    match = re.search(r'/cartoon/(\d+)/?', link)
    if match:
        return int(match.group(1))
    if link.isdigit():
        return int(link)
    return None


def _require_superuser(request):
    return (
        request.user.is_authenticated
        and request.user.is_active
        and request.user.is_superuser)


@login_required
def admin_default_avatar_crop(request, pk):
    """Страница обрезки общесайтового аватара по умолчанию, доступна
    только суперпользователю. Открывается со страницы редактирования
    SiteSettings в админке (см. SiteSettingsAdmin.response_change),
    где вставленная ссылка разбирается и валидируется - эта вьюха
    независимо перепроверяет права и пригодность мульта, поскольку
    один лишь URL легко угадать/подделать кому угодно."""
    if not _require_superuser(request):
        return HttpResponseForbidden(
            'Только суперпользователь может это сделать.')
    cartoon = get_object_or_404(Cartoon, pk=pk)
    fc = _frames_count(cartoon)
    if not cartoon.preview or not (1 <= fc <= 10):
        messages.error(
            request,
            'У этого мульта нет подходящего превью для аватара '
            '(нужно от 1 до 10 кадров).')
        return redirect('admin:cartoons_sitesettings_change', 1)
    return render(request, 'cartoons/admin_default_avatar_crop.html', {
        'cartoon': cartoon,
    })


@require_POST
def set_default_avatar(request, pk):
    if not _require_superuser(request):
        return JsonResponse({'error': 'forbidden'}, status=403)

    cartoon = get_object_or_404(Cartoon, pk=pk)
    fc = _frames_count(cartoon)
    if not (1 <= fc <= 10):
        return JsonResponse(
            {'error': 'Мульт должен иметь от 1 до 10 кадров'}, status=400)
    if not cartoon.preview:
        return JsonResponse({'error': 'У мульта нет превью'}, status=400)

    try:
        body = _json_body(request) or {}
    except JSONBodyTooLarge:
        return _json_too_large()

    try:
        avatar_content = _build_avatar_gif(cartoon, body)
    except Exception:
        logger.exception(
            "Не удалось собрать аватар по умолчанию из мульта %s", cartoon.pk)
        return JsonResponse(
            {'error': 'Не удалось создать аватар'}, status=500)

    site_settings, _ = SiteSettings.objects.get_or_create(pk=1)
    if site_settings.default_avatar_gif:
        site_settings.default_avatar_gif.delete(save=False)
    site_settings.default_avatar_gif.save(
        'default_avatar.gif', avatar_content, save=False)
    with transaction.atomic():
        site_settings.save(update_fields=["default_avatar_gif"])
        record_security(
            "settings", target="sitesettings", pk=site_settings.pk,
            changes={"default_avatar_gif": True},
        )

    return JsonResponse({
        'ok': True,
        'avatar_url': site_settings.default_avatar_gif.url,
    })


@require_GET
def get_avatar_cartoons(request):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'login_required'}, status=401)

    per_page = 12
    offset = _int_param(request, 'offset', 0)

    qs = Cartoon.objects.filter(
        author=request.user, studio=None).only(
        'id', 'title', 'preview', 'frame_count')

    eligible = [
        {'id': c.id, 'title': c.title,
            'preview_url': c.preview.url if c.preview else None}
        for c in qs
        if 1 <= _frames_count(c) <= 10
    ]

    page = eligible[offset:offset + per_page]
    has_next = offset + per_page < len(eligible)

    return JsonResponse({'cartoons': page, 'has_next': has_next})


def verify_email(request, token):
    token_obj = get_object_or_404(EmailVerificationToken, token=token)

    if not token_obj.is_valid():
        return render(request, 'registration/verification_invalid.html', {
            'message':
            'Срок действия ссылки истёк. Запросите подтверждение снова.'
        })

    user = token_obj.user
    user.is_active = True
    user.save()

    # Удаляем токен, чтобы нельзя было использовать повторно
    token_obj.delete()

    # Автоматически входим пользователя (опционально)
    editor_return = request.session.get("pending_editor_return", {})
    cartoon_return = request.session.get("pending_cartoon_return", {})
    if two_factor.factor_for(user) or admin_access.required(user):
        return redirect("login")
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    if editor_return.get("user") == user.pk:
        request.session.pop("pending_editor_return", None)
        params = QueryDict(mutable=True)
        if editor_return["parent"]:
            params["continue"] = str(editor_return["parent"])
        if editor_return["draft"]:
            request.session["editor_draft_recovery"] = editor_return
            params["recover"] = "1"
        target = reverse("editor_create")
        if params:
            target += "?" + params.urlencode()
        return redirect(target)

    if cartoon_return.get("user") == user.pk:
        request.session.pop("pending_cartoon_return", None)
        cartoon_id = cartoon_return["cartoon"]
        if Cartoon.objects.filter(pk=cartoon_id).exists():
            return redirect("detail", pk=cartoon_id)

    return render(
        request,
        'registration/verification_success.html',
        {'user': user}
    )


def verification_sent(request):
    return render(request, 'registration/verification_sent.html')


def privacy_policy(request):
    return render(request, 'cartoons/privacy_policy.html')


def resend_verification(request):
    # Получаем id пользователя из сессии
    user_id = request.session.get('pending_user_id')
    if not user_id:
        messages.error(request, 'Не найден пользователь для повторной отправки\
. Зарегистрируйтесь снова.')
        return redirect('register')

    try:
        user = User.objects.get(id=user_id, is_active=False)
    except User.DoesNotExist:
        messages.error(request, 'Пользователь не найден или уже активирован.')
        return redirect('login')

    # Получаем или создаём токен
    token, created = EmailVerificationToken.objects.get_or_create(user=user)

    # Проверяем, прошло ли достаточно времени с последней отправки (60 секунд)
    if not created:
        time_since_last = (timezone.now() - token.updated_at).total_seconds()
        if time_since_last < 60:
            messages.error(
                request,
                f'Повторная отправка доступна через \
{60 - int(time_since_last)} секунд.'
            )
            return redirect('verification_sent')

    # send_verification_email сама обновляет токен (expires_at,
    # updated_at) через update_or_create и отправляет письмо.
    send_verification_email(user)

    messages.success(request, 'Письмо с подтверждением отправлено повторно.')
    return redirect('verification_sent')


def _resolve_user_by_identifier(raw):
    """Находит цель для UserBlock по произвольному тексту - это
    может быть голый C-key или вставленная ссылка на профиль (C-key
    и есть последний сегмент этой ссылки): пользователь может
    добавить кого-то в чёрный список "по нику или ссылке"."""
    raw = (raw or '').strip()
    if not raw:
        return None
    if '/' in raw:
        segments = [s for s in raw.split('/') if s]
        raw = segments[-1] if segments else raw
    return User.objects.filter(username=raw).first()


@require_POST
@transaction.atomic
def toggle_block_user(request, username):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'login_required'}, status=401)
    target = get_object_or_404(User, username=username)
    if target == request.user:
        return JsonResponse({'error': 'forbidden'}, status=400)
    if target.is_staff:
        return JsonResponse({'error': 'forbidden'}, status=403)
    subscriptions.lock_pair(request.user, target)
    block, created = UserBlock.objects.get_or_create(
        blocker=request.user, blocked=target)
    if not created:
        block.delete()
        blocked = False
    else:
        blocked = True
    return JsonResponse({'blocked': blocked})


@require_POST
@transaction.atomic
def blocklist_add(request):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'login_required'}, status=401)
    try:
        body = _json_body(request)
    except JSONBodyTooLarge:
        return _json_too_large()
    if body is None:
        return JsonResponse({'error': 'Неверный формат данных'}, status=400)

    from .models import Studio, StudioSettings
    raw = _str_field(body, "identifier").strip().rstrip("/")
    handle = raw.split("/")[-1].lstrip("@")
    studio = Studio.objects.filter(handle__iexact=handle).first()
    if studio:
        prefs = StudioSettings.objects.get_or_create(user=request.user)[0]
        prefs.blocked.add(studio)
        prefs.following.remove(studio)
        studio.subscriptions.remove(request.user)
        return JsonResponse({
            "username": studio.handle, "display_name": studio.name,
            "author_badge": studio.badge_value,
            "profile_url": studio.profile_url,
            "block_url": reverse("studio_unblock", args=[studio.pk]),
        })
    target = _resolve_user_by_identifier(raw)
    if target is None:
        return JsonResponse(
            {'error': 'Пользователь не найден'}, status=404)
    if target == request.user:
        return JsonResponse(
            {'error': 'Нельзя заблокировать самого себя'}, status=400)
    if target.is_staff:
        return JsonResponse(
            {'error': 'Нельзя заблокировать этого пользователя'}, status=403)

    subscriptions.lock_pair(request.user, target)
    UserBlock.objects.get_or_create(blocker=request.user, blocked=target)
    return JsonResponse({
        'ok': True,
        'username': target.username,
        'display_name': _display_name(target),
        'author_badge': _profile_badge(target),
        'profile_url': _profile_url(target),
        'block_url': reverse(
            'toggle_block_user', args=[target.username]),
    })


@require_POST
def toggle_cartoon_pin(request, pk):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'login_required'}, status=401)
    cartoon = get_object_or_404(Cartoon, pk=pk)
    if cartoon.author != request.user:
        return JsonResponse({'error': 'forbidden'}, status=403)
    cartoon.is_pinned = not cartoon.is_pinned
    cartoon.save(update_fields=['is_pinned'])
    return JsonResponse({'pinned': cartoon.is_pinned})


@login_required
def account_settings(request):
    pref, _ = UserPreference.objects.get_or_create(user=request.user)
    blocklist = User.objects.filter(
        blocked_by_users__blocker=request.user
    ).select_related('preference').order_by('username')
    context = {
        'password_form': PasswordChangeForm(user=request.user),
        'current_username': request.user.username,
        'current_display_name': pref.display_name,
        'current_description': pref.description,
        'appearance': pref,
        "blocked_studios": getattr(
            request.user, "studiosettings", None,
        ),
        'blocklist': blocklist,
    }
    return render(request, 'cartoons/account_settings.html', context)


@require_POST
@login_required
def update_appearance(request):
    theme = request.POST.get('theme')
    badge = request.POST.get('badge')
    if theme not in ('default', 'scary') or badge not in (
            'none', 'pumpkin', 'fan'):
        return HttpResponseForbidden('Недопустимый вариант оформления')

    UserPreference.objects.get_or_create(user=request.user)
    allowed = UserPreference.objects.filter(user=request.user)
    if theme == 'scary':
        allowed = allowed.filter(scary_theme_allowed=True)
    if badge == "fan":
        allowed = allowed.filter(fan_manual_until__gte=timezone.localdate())
    if badge == 'pumpkin':
        allowed = allowed.filter(pumpkin_badge_allowed=True)
    # Проверка разрешений и запись - один UPDATE, без гонки с отзывом.
    if not allowed.update(profile_theme=theme, profile_badge=badge):
        return HttpResponseForbidden('Это оформление вам недоступно')
    messages.success(request, 'Оформление сохранено.')
    return redirect(reverse('account_settings') + '?tab=appearance')


@require_POST
def manage_appearance(request, username):
    if not (request.user.is_authenticated and request.user.is_active
            and request.user.is_superuser):
        return HttpResponseForbidden()
    theme = request.POST.get('scary_theme_allowed')
    badge = request.POST.get('pumpkin_badge_allowed')
    if theme not in ('0', '1') or badge not in ('0', '1'):
        return HttpResponseForbidden('Недопустимые параметры доступа')
    target = get_object_or_404(User, username=username)
    UserPreference.objects.get_or_create(user=target)
    # Отзыв доступа сразу отключает выбранное оформление.
    changes = {
        'scary_theme_allowed': theme == '1',
        'pumpkin_badge_allowed': badge == '1',
    }
    if "fan_manual_until" in request.POST:
        raw = request.POST["fan_manual_until"]
        try:
            expiry = date.fromisoformat(raw) if raw else None
        except ValueError:
            return HttpResponseForbidden("Недопустимая дата")
        changes["fan_manual_until"] = expiry
    if theme == '0':
        changes['profile_theme'] = 'default'
    if badge == '0' and not UserPreference.objects.filter(
            user=target, profile_badge="fan").exists():
        changes['profile_badge'] = 'none'
    UserPreference.objects.filter(user=target).update(**changes)
    logger.info('Appearance access updated by user %s for user %s: %s',
                request.user.pk, target.pk, changes)
    return redirect('user_profile', username=target.username)


@require_POST
@login_required
@transaction.atomic
def change_password(request):
    form = PasswordChangeForm(user=request.user, data=request.POST)
    if form.is_valid():
        user = form.save()
        update_session_auth_hash(request, user)
        messages.success(request, 'Пароль успешно изменён.')
    else:
        for errors in form.errors.values():
            for error in errors:
                messages.error(request, error)
    return redirect(reverse('account_settings') + '?tab=password')


@require_POST
@login_required
def update_username(request):
    """Меняет C-key (User.username) - технический идентификатор для
    входа и ссылки на профиль. Требования те же, что раньше были у
    ника: до 15 символов, только буквы/цифры/@/./+/-/_."""
    new_username = request.POST.get('username', '').strip()
    redirect_url = reverse('account_settings') + '?tab=profile'

    if not new_username or new_username == request.user.username:
        return redirect(redirect_url)

    if len(new_username) > 15:
        messages.error(
            request, 'C-key не может быть длиннее 15 символов.')
        return redirect(redirect_url)
    try:
        User._meta.get_field('username').run_validators(new_username)
    except Exception:
        messages.error(
            request,
            'C-key может содержать только буквы, цифры и символы '
            '@/./+/-/_')
        return redirect(redirect_url)
    if User.objects.filter(
            username=new_username).exclude(pk=request.user.pk).exists():
        messages.error(request, 'Этот C-key уже занят.')
        return redirect(redirect_url)

    from .models import Studio
    if Studio.objects.filter(handle__iexact=new_username).exists():
        messages.error(request, "Этот C-key уже занят студией.")
        return redirect(redirect_url)
    request.user.username = new_username
    request.user.save(update_fields=['username'])
    messages.success(request, 'C-key изменён.')
    return redirect(redirect_url)


@require_POST
@login_required
def update_display_name(request):
    new_name = request.POST.get('display_name', '').strip()
    redirect_url = reverse('account_settings') + '?tab=profile'

    if len(new_name) > 15:
        messages.error(
            request, 'Отображаемое имя не может быть длиннее 15 символов.')
        return redirect(redirect_url)

    pref, _ = UserPreference.objects.get_or_create(user=request.user)
    pref.display_name = new_name
    pref.save(update_fields=['display_name'])
    messages.success(request, 'Отображаемое имя сохранено.')
    return redirect(redirect_url)


@require_POST
@login_required
def update_description(request):
    text = request.POST.get('description', '').strip()
    if len(text) > 1000:
        messages.error(
            request, 'Описание слишком длинное (макс. 1000 символов)')
        return redirect(reverse('account_settings') + '?tab=description')
    pref, _ = UserPreference.objects.get_or_create(user=request.user)
    pref.description = text
    pref.save(update_fields=['description'])
    messages.success(request, 'Описание сохранено.')
    return redirect(reverse('account_settings') + '?tab=description')
