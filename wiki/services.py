import re
import unicodedata
from datetime import timedelta

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F, Q
from django.http import Http404
from django.utils import timezone

from .models import Event, Name, Page, Picture, Revision


class Conflict(Exception):
    pass


def title_of(value):
    title = " ".join(
        unicodedata.normalize("NFC", value).replace("_", " ").split()
    )
    if not re.fullmatch(r"[\w ().-]{1,100}", title) or not any(
        c.isalnum() for c in title
    ):
        raise Conflict("Укажите название до 100 символов.")
    if title.casefold() in {
        "edit",
        "revision",
        "history",
        "diff",
        "pending",
        "special",
        "manage",
        "главная",
    }:
        raise Conflict("Служебное название занято.")
    return title


def visible(user):
    qs = Revision.objects.select_related(
        "page", "author", "reviewer", "parent"
    ).order_by("-id")
    if user.is_staff:
        return qs
    qs = qs.filter(hidden=False, page__deleted=False)
    if not user.is_authenticated:
        return qs.filter(state="public")
    return qs.filter(~Q(state="rejected") | Q(author=user))


def revision(page, user, number):
    if not re.fullmatch(r"[0-9]{1,9}\.[0-9]{1,9}", number):
        raise Http404
    major, minor = number.split(".")
    try:
        return visible(user).get(page=page, major=major, minor=minor)
    except Revision.DoesNotExist:
        raise Http404


def can_create(user):
    return user.is_staff or user.date_joined <= timezone.now() - timedelta(
        days=1
    )


def pictures(user):
    qs = Picture.objects.all()
    condition = Q(revisions__in=visible(user).order_by())
    if user.is_authenticated:
        condition |= Q(owner=user)
    return qs.filter(condition).distinct()


def lock(page):
    if not Page.objects.filter(pk=page.pk, serial=page.serial).update(
        serial=F("serial") + 1
    ):
        raise Conflict("Статья уже изменилась. Обновите страницу.")
    page.serial += 1


def log(page, user, detail):
    Event.objects.create(page=page, actor=user, detail=detail)


@transaction.atomic
def submit(user, page, action, data):
    if not user.is_authenticated or not user.is_active:
        raise PermissionDenied
    staff = user.is_staff
    if action != "save" and not staff:
        raise PermissionDenied
    if page.pk:
        lock(page)
    elif (
        action != "save"
        or (page.home and not staff)
        or not can_create(user)
    ):
        raise PermissionDenied
    else:
        page.title = (
            "Главная" if page.home else title_of(data.get("title", ""))
        )
        page.save()
        Name.objects.create(page=page, key=page.title.casefold())
    if action == "restore" and page.deleted:
        page.deleted = False
        page.save(update_fields=["deleted"])
        log(page, user, "Восстановление статьи")
        return
    if page.deleted:
        raise Http404
    if action == "rename" and not page.home:
        title = title_of(data.get("title", ""))
        name, _ = Name.objects.get_or_create(
            key=title.casefold(), defaults={"page": page}
        )
        if name.page_id != page.pk:
            raise Conflict("Адрес уже занят.")
        log(page, user, f"{page.title} -> {title}")
        page.title = title
        page.save(update_fields=["title"])
        return
    if action == "delete":
        page.deleted = True
        page.save(update_fields=["deleted"])
        log(page, user, "Удаление статьи")
        return
    live = page.live
    parent = revision(page, user, data.get("parent", "")) if live else None
    if action == "hide" and parent and parent != live:
        parent.hidden = not parent.hidden
        parent.save(update_fields=["hidden"])
        log(
            page,
            user,
            ("Скрыта " if parent.hidden else "Открыта ") + str(parent),
        )
        return
    if data.get("base", "") != (str(live) if live else ""):
        raise Conflict("Опубликована другая версия. Сравните изменения.")
    if parent and parent.hidden:
        raise Conflict("Редакция скрыта.")
    if staff and action == "save" and parent and parent.state == "pending":
        action = "review"
    if action in ("accept", "reject", "review"):
        if not parent or parent.state != "pending" or parent.base != live:
            raise Conflict("Предложение уже рассмотрено или устарело.")
        parent.state = "rejected" if action == "reject" else "approved"
        parent.reviewer = user
        parent.reviewed = timezone.now()
        if action == "reject":
            parent.reason = data.get("reason", "").strip()[:300]
        parent.save()
        if action == "reject":
            if not parent.reason:
                raise Conflict("Укажите причину отказа.")
            log(page, user, f"Отклонена {parent}")
            return
    elif action == "verify":
        if not live or live.major or live != parent:
            raise Conflict("Нельзя проверить эту редакцию.")
    elif action == "rollback":
        if not live or parent.state != "public" or live == parent:
            raise Conflict("Выберите опубликованную редакцию.")
    elif action == "save":
        if (
            live
            and parent != live
            and not (parent.state == "pending" and parent.base == live)
        ):
            raise Conflict("Основа больше не актуальна.")
    else:
        raise Http404
    exact = action in ("verify", "accept", "rollback")
    text = (
        parent.text if exact else data.get("text", "").replace("\r\n", "\n")
    )
    if not text.strip() or len(text) > 60000 or "\x00" in text:
        raise Conflict("Нужен текст статьи до 60 000 символов.")
    if live and action in ("save", "review") and text == live.text:
        raise Conflict("Текст не изменился.")
    major = live.major if live else 0
    state = "public"
    if action == "verify" or (page.home and not live) or (major and staff):
        major += 1
        minor = 0
    else:
        minor = (
            page.editions.filter(major=major)
            .order_by("-minor")
            .values_list("minor", flat=True)
            .first()
            or 0
        ) + 1
        if major:
            state = "pending"
    summary = data.get("summary", "").strip()[:220]
    if exact:
        summary = {
            "verify": "Первая проверка",
            "accept": parent.summary,
            "rollback": f"Возврат к {parent}",
        }[action]
    row = Revision.objects.create(
        page=page,
        major=major,
        minor=minor,
        author=parent.author if action in ("accept", "verify") else user,
        base=live,
        parent=parent,
        state=state,
        text=text,
        summary=summary,
        reviewer=user if staff else None,
    )
    ids = set(re.findall(r"\(wiki-file:([0-9]{1,18})\)", text))
    files = list(pictures(user).filter(pk__in=ids).only("id"))
    if len(files) != len(ids) or len(ids) > 20:
        raise Conflict("Недоступные изображения или больше 20 файлов.")
    row.pictures.add(*files)
    if state == "public":
        page.live = row
        page.save(update_fields=["live"])
        page.editions.filter(state="pending").update(
            state="stale", reviewed=timezone.now()
        )
        log(page, user, f"Публикация {row}")
    return row
