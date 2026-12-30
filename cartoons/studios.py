from collections import Counter
from datetime import timedelta
import secrets
import uuid

from django import forms
from django.contrib import messages
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied, ObjectDoesNotExist
from django.db import transaction, IntegrityError
from django.db.models import Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods
from django.views.decorators.cache import never_cache

from .notifications import notify
from . import leaves, medals, trump, ratelimit
from .models import (
    Cartoon,
    Credit,
    LeafEntry,
    Medal,
    Mute,
    Seat,
    Studio,
    StudioPost,
    StudioSettings,
    UserBlock,
)

ROLES = {
    "deputy": "Заместитель",
    "team": "Менеджер",
    "chat": "Модератор",
    "money": "Казначей",
    "works": "Редактор",
    "look": "Оформитель",
    "board": "Совет",
}
GROUPS = {
    "team": "Состав",
    "chat": "Модерация",
    "money": "Бюджет",
    "works": "Мульты",
    "look": "Оформление",
    "roles": "Роли",
    "rules": "Правила",
}
MODES = {
    "owner": "Я всем управляю",
    "joint": "Решаем вместе",
    "vote": "Выбираем директора",
    "rotate": "Управляем по очереди",
    "custom": "Свои правила",
}
ACTIONS = {
    "accept": "team",
    "remove": "team",
    "invite": "team",
    "assign": "roles",
    "avatar": "look",
    "style": "look",
    "rules": "rules",
    "medal": "money",
    "promote": "money",
    "mute": "chat",
    "hide": "chat",
    "archive": "works",
    "restore": "works",
    "pin": "works",
    "close": "rules",
    "successor": "rules",
}
DAY = timedelta(days=1)


def choices(label, options):
    return forms.ChoiceField(label=label, choices=options.items())


class Rules(forms.Form):
    admission = choices(
        "Приём",
        {
            "invite": "По приглашению",
            "apply": "По заявке",
            "open": "Открытый",
            "closed": "Закрыт",
        },
    )
    method = choices(
        "Как выбрать директора",
        {
            "manual": "Преемник",
            "vote": "Выборы",
            "rotate": "По очереди",
            "random": "Жребий",
            "contest": "Конкурс мультов",
        },
    )
    term = choices(
        "Срок в днях",
        {str(n): str(n or "Без срока") for n in (0, 7, 30, 90, 180, 365)},
    )
    voters = choices(
        "Кто голосует",
        {
            "all": "Все",
            "board": "Совет",
            "roles": "С управляющими ролями",
        },
    )
    tenure = forms.IntegerField(
        label="Минимальный стаж в днях", min_value=0, max_value=800
    )
    threshold = choices(
        "Для принятия нужно",
        {
            "half": "Больше половины",
            "two": "Не менее двух третей",
            "all": "Единогласно",
        },
    )
    hours = choices(
        "Срок голосования в часах",
        {str(n): str(n) for n in (12, 24, 72, 168)},
    )
    limit = forms.IntegerField(
        label="Расходы за 7 дней (0 - запрет, -1 - без лимита)",
        min_value=-1,
        max_value=100000000,
    )
    publishing = choices(
        "Публикация", {"all": "Все", "staff": "Директор и редакторы"}
    )


for key, label in GROUPS.items():
    options = {"director": "Директор", "vote": "Голосование"}
    if key not in ("roles", "rules"):
        options["staff"] = "Директор и помощники"
    Rules.base_fields[key] = choices(label, options)


def preset(mode):
    r = dict.fromkeys(GROUPS, "staff")
    r.update(rules="director", roles="director")
    r.update(
        admission="invite",
        method="manual",
        term="0",
        voters="all",
        tenure=0,
        threshold="half",
        hours="72",
        limit=10000,
        publishing="all",
    )
    if mode == "joint":
        r.update(dict.fromkeys(GROUPS, "vote"))
        r.update(method="vote")
    elif mode in ("vote", "rotate"):
        r.update(
            method=mode,
            term="90" if mode == "vote" else "30",
            rules="vote",
        )
    return r


def check(ok):
    if not ok:
        raise PermissionDenied


def number(value):
    if (
        not str(value).isascii()
        or not str(value).isdigit()
        or len(str(value)) > 12
    ):
        raise ValueError("Проверьте номер.")
    return int(value)


def active(user):
    check(
        user.is_authenticated
        and not Mute.active().filter(user=user).exists()
    )


def publisher(user, value, *targets, comment=False):
    if not value:
        return None
    check(
        str(value).isascii()
        and str(value).isdigit()
        and len(str(value)) <= 12
    )
    active(user)
    s = get_object_or_404(
        Studio.objects.select_for_update(),
        pk=number(value),
        muted=False,
        closing=None,
    )
    m = get_object_or_404(Seat, studio=s, user=user, state="member")
    if comment:
        check(
            not m.silent
            and not s.blockers.filter(user_id__in=targets).exists()
        )
        check(
            not UserBlock.objects.filter(
                blocker_id__in=targets, blocked=user
            ).exists()
        )
    else:
        check(
            s.rules["publishing"] == "all"
            or s.director_id == user.pk
            or set(m.roles) & {"works", "deputy"}
        )
    return s


def alert(s, person, u, text):
    if (
        not StudioSettings.objects.filter(
            user=person, alerts=False
        ).exists()
        and not s.blockers.filter(user=person).exists()
        and not UserBlock.objects.filter(
            blocker=person, blocked=u
        ).exists()
    ):
        notify(person.pk, "studio", u, message=f"{s.name} - {text}")


def published(c):
    s = c.studio
    log(s, c.author, "Вышел мульт - " + c.title, "history", cartoon=c)
    from .notifications import studio_notice

    groups = s.studio_followers.filter(closing=None, muted=False)
    for pk in groups.values_list("pk", flat=True):
        studio_notice(pk, "publish", c.author, cartoon=c)
    for uid in (
        s.followers.filter(alerts=True)
        .exclude(user__blocked_users__blocked=c.author)
        .order_by("user_id")
        .values_list("user_id", flat=True)
    ):
        notify(uid, "publish", c.author, cartoon=c)


def spend(s, user, amount, kind, cartoon, key=None):
    limit = s.rules["limit"]
    spent = (
        s.leafentry_set.filter(
            amount__lt=0, created__gt=timezone.now() - 7 * DAY
        ).aggregate(n=Sum("amount"))["n"]
        or 0
    )
    if (
        amount <= 0
        or amount > s.balance()
        or (limit >= 0 and amount - spent > limit)
    ):
        raise ValueError("Недостаточно листиков или превышен лимит.")
    return LeafEntry.objects.create(
        studio=s,
        actor_user=user,
        amount=-amount,
        kind=kind,
        reason=cartoon.title[:200],
        cartoon=cartoon,
        key=key or str(uuid.uuid4()),
    )


def log(s, u, text, kind="log", **kw):
    post = StudioPost.objects.create(
        studio=s, author=u, text=text, kind=kind, **kw
    )
    from .studio_mail import CHAT
    if kind in CHAT:
        audience = members(s).filter(quiet=False).exclude(user=u).exclude(
            user__blocked_users__blocked=u,
        )
        post.unseen.add(*audience.values_list("pk", flat=True))
    return post


def history(s):
    return (
        s.studiopost_set.filter(kind="history")
        .filter(
            Q(cartoon=None) | Q(cartoon__in=s.cartoon_set.discoverable())
        )
        .select_related("author__preference", "cartoon")
        .order_by("-pk")
    )


def members(s):
    return (
        s.seat_set.filter(state="member")
        .select_related("user")
        .order_by("joined", "pk")
    )


def electorate(s):
    now = timezone.now()
    days = max(
        s.rules["tenure"], 7 if s.rules["admission"] == "open" else 0
    )
    return [
        m
        for m in members(s)
        if m.voting
        and m.joined <= now - days * DAY
        and (
            m.joined > now - 30 * DAY
            or m.user.access_logs.filter(
                last_seen__gt=now - 30 * DAY
            ).exists()
            or (m.user.last_login and m.user.last_login > now - 30 * DAY)
            or s.studiopost_set.filter(
                author=m.user, created__gt=now - 30 * DAY
            ).exists()
        )
        and (
            s.rules["voters"] == "all"
            or (s.rules["voters"] == "board" and "board" in m.roles)
            or (s.rules["voters"] == "roles" and m.roles)
        )
    ]


def appoint(s, user):
    s.director = user
    s.since = timezone.now()
    s.revision += 1
    s.save()
    if user:
        log(s, user, "Новый директор - " + user.username, "history")


def start(s, u, text, kind="poll", **data):
    ids = [m.user_id for m in electorate(s)]
    if not ids:
        raise ValueError(
            "Некому голосовать. Проверьте стаж и состав совета."
        )
    data.update(ids=ids, votes={}, rev=s.revision)
    event = log(
        s,
        u,
        text,
        kind,
        data=data,
        ends=timezone.now() + timedelta(hours=int(s.rules["hours"])),
    )
    from .notifications import studio_notice
    studio_notice(s.pk, "studio", message=text[:120], studio_event=event)
    for person in (
        s.seat_set.filter(state="member")
        .exclude(user__studiosettings__alerts=False)
        .exclude(user__studiosettings__blocked=s)
        .order_by("user_id")
    ):
        if person.user_id != getattr(u, "pk", None):
            notify(
                person.user_id,
                "studio",
                message="Началось голосование - " + text[:120],
                studio_event=event,
            )
    return event


def election(s, forced=False):
    if (
        s.protected
        or s.studiopost_set.filter(
            kind__in=["election", "contest"], ends__isnull=False
        ).exists()
    ):
        return
    method = s.rules["method"]
    candidates = [m.user for m in electorate(s) if m.candidate]
    if not candidates or (method == "manual" and not forced):
        return
    if forced or method == "vote":
        start(
            s,
            None,
            "Выборы директора",
            "election",
            options={str(u.pk): u.username for u in candidates},
        )
    elif method == "contest":
        start(
            s,
            None,
            "Конкурс на должность директора",
            "contest",
            options={},
            eligible=[u.pk for u in candidates],
        )
    elif method == "random":
        appoint(s, secrets.choice(candidates))
    else:
        i = (
            candidates.index(s.director) + 1
            if s.director in candidates
            else 0
        )
        appoint(s, candidates[i % len(candidates)])


def describe(op, args):
    titles = {
        "invite": "Пригласить",
        "accept": "Принять",
        "remove": "Исключить",
        "assign": "Назначить роли",
        "mute": "Изменить доступ к чату",
        "style": "Изменить оформление",
        "rules": "Изменить правила",
        "close": "Закрыть студию через 7 дней",
        "hide": "Скрыть сообщение",
        "medal": "Медаль за 1000 листиков",
        "promote": "Козырное место",
        "pin": "Закрепить мульт",
        "avatar": "Установить аватар",
        "archive": "Убрать в архив",
        "restore": "Вернуть в альбом",
        "successor": "Передать управление",
    }
    details = []
    labels = {
        "handle": "Логин",
        "name": "Название",
        "about": "Описание",
        "hiring": "Набор",
        "tags": "Интересы",
        "avatar_id": "Аватарка",
        "scary": "Страшная тема",
        "profile_badge": "Значок",
        "single": "Один кадр",
        "amount": "Листики",
        "silent": "Запрет общения",
        "craft": "Творческие роли",
    }
    for k, v in args.items():
        if op == "rules":
            field = Rules.base_fields[k]
            options = dict(getattr(field, "choices", []))
            details.append(f"{field.label} - {options.get(v, v)}")
        elif k == "profile_badge":
            names = dict(Studio._meta.get_field("profile_badge").choices)
            details.append("Значок - " + names[v])
        elif k == "person":
            details.append("@" + User.objects.get(pk=v).username)
        elif k == "roles":
            details.append(", ".join(ROLES[r] for r in v) or "Без ролей")
        elif k == "id":
            if op == "hide":
                details.append("Сообщение")
            else:
                work = Cartoon.objects.visible().get(pk=v, is_draft=False)
                details.append(work.title or "Без названия")
        else:
            if isinstance(v, bool):
                v = "да" if v else "нет"
            details.append(f"{labels[k]} - {v or 'нет'}")
    return " · ".join([titles[op], *details])


def check_badge(s, badge):
    check(
        badge == "none"
        or (badge == "pumpkin" and s.pumpkin_badge_allowed)
        or (badge == "fan" and s.fan_allowed)
    )


def apply(s, u, op, d):
    seats = s.seat_set
    if op in (
        "invite",
        "accept",
        "remove",
        "assign",
        "mute",
        "successor",
    ):
        person = User.objects.get(pk=d["person"])
        if op == "invite":
            check(
                s.rules["admission"] != "closed"
                and not seats.filter(user=person).exists()
            )
            check(
                not StudioSettings.objects.filter(
                    user=person, invites=False
                ).exists()
                and not s.blockers.filter(user=person).exists()
            )
            check(
                not UserBlock.objects.filter(
                    blocker=person, blocked=u
                ).exists()
            )
            seats.create(user=person, state="invite")
            alert(s, person, u, "Приглашение в студию")
        elif op == "accept":
            check(s.rules["admission"] == "apply")
            m = seats.get(user=person, state="apply")
            m.state = "member"
            m.joined = timezone.now()
            m.save()
        else:
            m = seats.get(user=person, state="member")
            if op == "successor":
                check(
                    not s.protected
                    and m.candidate
                    and s.rules["method"] == "manual"
                )
                appoint(s, person)
            elif op == "remove":
                check(
                    person != s.director
                    and not (s.protected and person == s.founder)
                )
                m.delete()
            elif op == "assign":
                m.roles = d["roles"]
                m.craft = d["craft"]
                m.save()
            else:
                check(person != s.director)
                m.silent = d["silent"]
                m.save()
    elif op == "style":
        old = s.name
        if "handle" in d:
            if User.objects.filter(username__iexact=d["handle"]).exists():
                raise ValueError("Этот логин занят пользователем.")
            s.handle = d["handle"]
        if "profile_badge" in d:
            check_badge(s, d["profile_badge"])
            s.profile_badge = d["profile_badge"]
        if d["scary"]:
            check(s.scary_allowed)
        if d["avatar_id"]:
            check(
                Cartoon.objects.discoverable()
                .filter(
                    studio=s,
                    pk=d["avatar_id"],
                    frame_count__range=(1, 10),
                )
                .exclude(preview="")
                .exists()
            )
        for k in (
            "name",
            "about",
            "tags",
            "hiring",
            "avatar_id",
            "scary",
        ):
            setattr(s, k, d[k])
        s.save()
        log(s, u, f"{old} - обновлено оформление {s.name}", "history")
    elif op == "rules":
        check(not s.protected or d["method"] == "manual")
        if d["method"] != s.rules["method"]:
            s.since = timezone.now()
        s.rules = d
        s.revision += 1
        s.save()
    elif op == "close":
        s.closing = timezone.now() + 7 * DAY
        s.save()
    elif op == "hide":
        post = s.studiopost_set.get(
            pk=d["id"],
            kind__in=[
                "chat",
                "idea",
                "news",
                "reply",
                "theme",
                "interest",
            ],
        )
        post.hidden = True
        post.save()
    else:
        c = (
            Cartoon.objects.visible()
            .select_for_update()
            .get(pk=d["id"], is_draft=False)
        )
        if op == "medal":
            check(
                c.in_album
                and c.author_id != u.pk
                and c.studio_id != s.pk
                and not c.medals.filter(studio=s).exists()
            )
            spend(s, u, medals.PRICE, "medal", c)
            Medal.objects.create(studio=s, cartoon=c)
        else:
            check(c.studio_id == s.pk)
            if op == "avatar":
                check(c.in_album and c.preview and 1 <= c.frame_count <= 10)
                s.avatar = c
                s.save(update_fields=["avatar"])
            elif op == "promote":
                check(c.in_album)
                trump.purchase(
                    u,
                    c.pk,
                    d["amount"],
                    str(uuid.uuid4()),
                    single=d["single"],
                    studio=s,
                )
            elif op == "pin":
                s.studiopost_set.filter(kind="pin").delete()
                if c.in_album:
                    log(s, u, c.title, "pin", cartoon=c)
            else:
                c.in_album = op == "restore"
                c.save(update_fields=["in_album"])
    log(s, u, describe(op, d), data={"op": op, "args": d})


FAIL = (ValueError, ObjectDoesNotExist, IntegrityError, PermissionDenied)


def finish(p, s):
    d = p.data
    votes = Counter(d["votes"].values())
    n = votes.total()
    result = "Не принято"
    valid = d["rev"] == s.revision and not s.muted and not s.closing
    if valid and p.kind == "contest":
        if d["options"]:
            start(
                s,
                None,
                "Выбор директора по работам",
                "election",
                options=d["options"],
            )
            result = "Начато голосование"
    elif valid and n and n * 2 >= len(d["ids"]):
        if p.kind == "poll":
            yes = votes["yes"]
            if {
                "half": yes * 2 > n,
                "two": yes * 3 >= 2 * n,
                "all": yes == n,
            }[s.rules["threshold"]]:
                try:
                    with transaction.atomic():
                        active(p.author)
                        check(members(s).filter(user=p.author).exists())
                        apply(s, p.author, d["op"], d["args"])
                    result = "Принято"
                except FAIL:
                    s.refresh_from_db()
                    result = "Не удалось выполнить"
        else:
            top = votes.most_common()
            if len(d["options"]) > 2 and top[0][1] * 2 <= n:
                start(
                    s,
                    None,
                    "Второй тур",
                    p.kind,
                    options={k: d["options"][k] for k, v in top[:2]},
                )
                result = "Второй тур"
            else:
                winner = secrets.choice(
                    [k for k, v in top if v == top[0][1]]
                )
                m = members(s).filter(user_id=winner).first()
                if m and p.kind == "artist":
                    log(
                        s,
                        m.user,
                        "Художник месяца - " + m.user.username,
                        "history",
                    )
                    result = "Выбран художник месяца"
                elif m and m.candidate and not s.protected:
                    appoint(s, m.user)
                    result = "Директор выбран"
    p.ends = None
    d["outcome"] = result
    p.text += " - " + result
    p.save()
    log(s, p.author, p.text, data={
        key: d[key] for key in ("op", "args", "outcome") if key in d
    })


def tick(s):
    now = timezone.now()
    for p in s.studiopost_set.filter(
        ends__lte=now, kind__in=["poll", "contest", "artist", "election"]
    ).order_by("pk"):
        try:
            with transaction.atomic():
                finish(p, s)
        except ValueError:
            p.ends = None
            p.save()
    term = int(s.rules["term"])
    if s.director_id is None:
        other = members(s).first()
        if other:
            s.protected = False
            appoint(s, other.user)
            election(s, True)
        elif not s.closing:
            s.closing = now + 7 * DAY
            s.save()
    if term and now >= s.since + term * DAY:
        if electorate(s):
            election(s)


def rules(data):
    f = Rules(data)
    if not f.is_valid():
        raise ValueError(f.errors.as_text())
    return f.cleaned_data


def clean(d, k, size, optional=False):
    v = d.get(k, "").strip()
    if len(v) > size or (not optional and not v):
        raise ValueError("Проверьте поле " + k)
    return v


def action(request, s, prefs):
    u = request.user
    d = request.POST
    op = d.get("op")
    if op == "settings":
        prefs.invites = "invites" in d
        prefs.alerts = "alerts" in d
        prefs.save()
        return
    if op == "credit":
        c = Credit.objects.get(
            pk=number(d.get("id")), user=u, confirmed=False
        )
        if "yes" in d:
            c.confirmed = True
            c.save()
        else:
            c.delete()
        return
    if not s:
        active(u)
        check(op == "create")
        mode = d.get("mode")
        check(mode in MODES)
        r = rules(d) if mode == "custom" else preset(mode)
        name = clean(d, "name", 48)
        if not leaves.transfer(
            u, -10000, "studio", "Создание студии " + name
        ):
            raise ValueError("Нужно 10 000 листиков.")
        s = Studio.objects.create(
            name=name,
            founder=u,
            director=u,
            rules=r,
            protected=mode == "owner"
            or (
                mode == "custom"
                and "protect" in d
                and r["method"] == "manual"
            ),
        )
        s.handle = f"studio-{s.pk}"
        while User.objects.filter(username__iexact=s.handle).exists():
            s.handle = "studio-" + uuid.uuid4().hex[:16]
        s.save(update_fields=["handle"])
        s.seat_set.create(user=u, candidate=True, roles=["board"])
        log(s, u, "Студия основана", "history")
        return s.pk
    seats = s.seat_set
    m = seats.filter(user=u).first()
    boss = s.director_id == u.pk
    posts = s.studiopost_set
    if op == "block":
        if prefs.blocked.filter(pk=s.pk).exists():
            prefs.blocked.remove(s)
        else:
            prefs.blocked.add(s)
            prefs.following.remove(s)
            s.subscriptions.remove(u)
        return
    if op == "correspondent":
        check(boss and not s.muted and not s.closing)
        active(u)
        seat = seats.get(pk=number(d.get("id")), state="member")
        check(seat.user_id != u.pk)
        seat.correspondent = "grant" in d
        seat.save(update_fields=["correspondent"])
        log(
            s,
            u,
            ("Выдано" if seat.correspondent else "Отозвано")
            + " право переписки - "
            + seat.user.username,
        )
        return
    if op == "leave" and m:
        m.delete()
        if boss:
            s.protected = False
            other = members(s).first()
            appoint(s, other.user if other else None)
            if other:
                election(s, True)
            else:
                s.closing = timezone.now() + 7 * DAY
                s.save()
        log(s, u, "Выход")
        return
    if op == "report" and m and m.state == "member":
        p = posts.get(
            pk=number(d.get("id")),
            kind__in=[
                "chat",
                "idea",
                "reply",
                "news",
                "theme",
                "interest",
            ],
        )
        if not posts.filter(kind="report", parent=p, author=u).exists():
            log(s, u, p.text, "report", parent=p)
        return
    active(u)
    if (
        op == "cancel"
        and boss
        and s.closing
        and s.closing > timezone.now()
    ):
        s.closing = None
        s.save()
        return
    check(not s.closing and not s.muted)
    if op == "follow":
        check(not prefs.blocked.filter(pk=s.pk).exists())
        if request.studio:
            from .identity import manager

            source = manager(request)
            check(source != s)
            if source.following.filter(pk=s.pk).exists():
                source.following.remove(s)
            else:
                source.following.add(s)
            return
        if prefs.following.filter(pk=s.pk).exists():
            prefs.following.remove(s)
        else:
            prefs.following.add(s)
            from .notifications import studio_notice

            studio_notice(s.pk, "follow", u)
        return
    if op == "join":
        policy = s.rules["admission"]
        check(policy != "closed" and (not m or m.state == "invite"))
        check(policy != "invite" or m)
        if not m:
            m = Seat(
                studio=s,
                user=u,
                state="apply" if policy == "apply" else "member",
            )
        else:
            m.state = "member"
        m.joined = timezone.now()
        m.save()
        log(s, u, "Заявка" if m.state == "apply" else "Вступление")
        return
    check(m and m.state == "member")
    if op == "elect":
        check(not s.protected and s.rules["method"] == "vote")
        check(boss or s.rules["rules"] == "vote")
        check(
            not posts.filter(
                kind="election", created__gt=timezone.now() - 7 * DAY
            ).exists()
        )
        election(s)
    elif op == "donate":
        token = uuid.UUID(d.get("token") or str(uuid.uuid4()))
        key = f"studio:{s.pk}:{u.pk}:{token.hex}"
        if LeafEntry.objects.filter(key=key).exists():
            return
        amount = number(d.get("amount"))
        check(0 < amount <= 1000000)
        if not leaves.transfer(u, -amount, "studio_in", s.name, key=key):
            raise ValueError("Недостаточно листиков.")
        LeafEntry.objects.create(
            studio=s,
            actor_user=u,
            amount=amount,
            kind="studio_in",
            reason="Взнос",
        )
    elif op == "release":
        check(
            s.protected and u == s.founder and d.get("confirm") == "yes"
        )
        s.protected = False
        s.revision += 1
        s.save()
        log(s, u, "Отказ от защиты основателя")
    elif op == "resign":
        if boss:
            check(not s.protected)
            other = (
                members(s).filter(candidate=True).exclude(user=u).first()
            )
            check(other)
            m.candidate = False
            appoint(s, other.user)
        m.correspondent = False
        m.roles = []
        m.save()
        log(s, u, "Отставка")
    elif op == "preferences":
        m.voting = "voting" in d
        m.candidate = "candidate" in d
        m.save()
    elif op == "emergency":
        check(
            not s.protected
            and (
                not s.director
                or not s.director.access_logs.filter(
                    last_seen__gt=timezone.now() - 60 * DAY
                ).exists()
                and max(s.since, s.director.last_login or s.since)
                < timezone.now() - 60 * DAY
            )
        )
        election(s, True)
    elif op == "artist":
        check(
            boss
            and not posts.filter(
                kind="artist", created__gt=timezone.now() - 30 * DAY
            ).exists()
        )
        start(
            s,
            u,
            "Художник месяца",
            "artist",
            options={str(i.user_id): i.user.username for i in members(s)},
        )
    elif op == "vote":
        p = posts.get(
            pk=number(d.get("id")),
            kind__in=["poll", "artist", "election"],
            ends__gt=timezone.now(),
        )
        data = p.data
        choice = d.get("choice")
        check(
            u.pk in data["ids"]
            and choice in data.get("options", ["yes", "no"])
        )
        data["votes"][str(u.pk)] = choice
        p.save()
        if len(data["votes"]) == len(data["ids"]):
            finish(p, s)
    elif op in ("chat", "idea", "reply", "news", "theme", "interest"):
        check(not m.silent)
        if op in ("news", "theme"):
            check(
                boss
                or "deputy" in m.roles
                or (
                    op == "theme"
                    and posts.filter(
                        kind="history",
                        text__startswith="Художник месяца",
                        author=u,
                        created__gt=timezone.now() - 30 * DAY,
                    ).exists()
                )
            )
        parent = None
        if op in ("reply", "interest"):
            parent = posts.get(
                pk=number(d.get("id")), kind="idea", hidden=False
            )
        return log(
            s,
            u,
            (
                "Хочу участвовать"
                if op == "interest"
                else clean(d, "text", 4000, hasattr(request, "attachment"))
            ),
            op,
            parent=parent,
            ends=timezone.now() + 7 * DAY if op == "theme" else None,
        )
    elif op in ("enter", "author"):
        c = Cartoon.objects.discoverable().get(
            pk=number(d.get("cartoon")), author=u, studio=s
        )
        if op == "author":
            person = seats.get(
                user__username=clean(d, "username", 150), state="member"
            ).user
            check(
                person != u
                and not UserBlock.objects.filter(
                    blocker=person, blocked=u
                ).exists()
            )
            alert(s, person, u, "Подтвердите участие в мульте " + c.title)
            Credit.objects.create(
                user=person, cartoon=c, craft=clean(d, "craft", 100)
            )
        else:
            p = posts.get(
                pk=number(d.get("id")),
                kind__in=["theme", "contest"],
                ends__gt=timezone.now(),
            )
            if p.kind == "contest":
                check(
                    u.pk in p.data["eligible"]
                    and str(u.pk) not in p.data["options"]
                    and c.created_at >= p.created
                )
                p.data["options"][
                    str(u.pk)
                ] = f"{u.username} - {c.title} №{c.pk}"
                p.save()
            check(not posts.filter(parent=p, cartoon=c).exists())
            log(s, u, c.title, "entry", parent=p, cartoon=c)
    else:
        check(op in ACTIONS)
        group = ACTIONS[op]
        access = s.rules[group]
        check(
            access == "vote"
            or boss
            or (access == "staff" and set(m.roles) & {group, "deputy"})
        )
        args = {}
        if op == "rules":
            args = rules(d)
        elif op == "style":
            args = dict(
                name=clean(d, "name", 48),
                about=clean(d, "about", 500, True),
                hiring=clean(d, "hiring", 100, True),
                tags=clean(d, "tags", 100, True),
                avatar_id=(
                    number(d.get("avatar")) if d.get("avatar") else None
                ),
                scary="scary" in d,
            )
            if "badge" in d:
                check_badge(s, d["badge"])
                args["profile_badge"] = d["badge"]
            check(len(args["tags"].split(",")) <= 3)
            if d.get("handle"):
                import re

                handle = clean(d, "handle", 40).lower()
                if handle != s.handle:
                    if not re.fullmatch("[a-z][a-z0-9_]{2,39}", handle):
                        raise ValueError(
                            "Логин - от 3 до 40 латинских букв, "
                            "цифр или _. Начните с буквы."
                        )
                    args["handle"] = handle
        elif op in (
            "invite",
            "accept",
            "remove",
            "assign",
            "mute",
            "successor",
        ):
            args["person"] = User.objects.get(
                username=clean(d, "username", 150)
            ).pk
            if op == "assign":
                args.update(
                    roles=sorted(set(d.getlist("roles")) & ROLES.keys()),
                    craft=clean(d, "craft", 100, True),
                )
            if op == "mute":
                args["silent"] = "silent" in d
        elif op != "close":
            args["id"] = number(d.get("id"))
            if op == "promote":
                args.update(
                    amount=number(d.get("amount")), single="single" in d
                )
        if access == "vote":
            start(
                s,
                u,
                describe(op, args),
                "poll",
                op=op,
                args=args,
            )
        else:
            apply(s, u, op, args)


@never_cache
@require_http_methods(["GET", "POST"])
def page(request, pk=None):
    u = request.user
    prefs = None
    if u.is_authenticated:
        prefs = StudioSettings.objects.get_or_create(user=u)[0]
    if request.method == "POST":
        check(prefs)
        if request.POST.get("op") not in ("leave", "block", "report"):
            limit = ratelimit.hit(request, "comment")
            if limit:
                messages.error(request, limit)
                return redirect(request.path)
        try:
            with transaction.atomic():
                s = (
                    get_object_or_404(
                        Studio.objects.select_for_update(), pk=pk
                    )
                    if pk
                    else None
                )
                if (
                    s
                    and not s.closing
                    and not s.muted
                    and request.POST.get("op") != "leave"
                ):
                    tick(s)
                op = request.POST.get("op")
                proposed = (
                    s and op in ACTIONS and s.rules[ACTIONS[op]] == "vote"
                )
                new = action(request, s, prefs)
                if isinstance(new, int):
                    return redirect("studio", pk=new)
                if s and request.POST.get("op") in (
                    "artist",
                    "vote",
                    "elect",
                    "emergency",
                ):
                    messages.success(
                        request,
                        (
                            "Голосование по кандидатам открыто."
                            if request.POST.get("op") == "artist"
                            else "Проверьте текущие голосования и результаты."
                        ),
                    )
                    return redirect(request.path + "?tab=polls")
                if proposed:
                    messages.success(
                        request, "Предложение отправлено на голосование."
                    )
                    return redirect(request.path + "?tab=polls")
                messages.success(request, "Изменения сохранены.")
                if op == "avatar":
                    return redirect("detail", pk=s.avatar_id)
                if s and "profile" in request.POST:
                    return redirect(s.profile_url)
        except PermissionDenied:
            if "ui" not in request.POST:
                raise
            messages.error(
                request,
                "Проверьте права, состав команды и срок голосования.",
            )
        except (ValueError, IntegrityError, ObjectDoesNotExist) as exc:
            messages.error(
                request,
                (
                    str(exc)
                    if isinstance(exc, ValueError)
                    else "Запись отсутствует или уже существует."
                ),
            )
        return redirect(request.get_full_path())
    ctx = dict(
        prefs=prefs,
        modes=MODES,
        roles=ROLES,
        form=Rules(initial=preset("owner")),
    )
    if pk is None:
        q = request.GET.get("q", "")[:100]
        ctx.update(
            items=Studio.objects.filter(
                Q(name__icontains=q)
                | Q(tags__icontains=q)
                | Q(hiring__icontains=q),
                closing=None,
                muted=False,
            ).order_by("name")[:100],
            q=q,
        )
        if prefs:
            ctx.update(
                mine=u.seat_set.filter(
                    Q(studio__closing=None)
                    | Q(studio__closing__gt=timezone.now())
                ).select_related("studio"),
                credits=u.credit_set.filter(
                    confirmed=False, cartoon__is_draft=False
                ),
            )
    else:
        s = get_object_or_404(Studio, pk=pk)
        if s.closing and s.closing <= timezone.now():
            from django.http import Http404

            raise Http404
        m = s.seat_set.filter(user=u).first() if prefs else None
        inside = m and m.state == "member"
        if not inside and s.handle:
            return redirect(s.profile_url)

        posts = s.studiopost_set.select_related("author").defer(
            "picture"
        ).order_by("-pk")
        works = s.cartoon_set.discoverable().order_by("-pk")
        ctx.update(
            s=s,
            seat=m,
            inside=inside,
            avatar_choices=works.filter(
                frame_count__range=(1, 10)
            ).exclude(preview=""),
            token=uuid.uuid4(),
            artist=posts.filter(
                kind="history",
                text__startswith="Художник месяца",
                created__gt=timezone.now() - 30 * DAY,
            ).first(),
            team=members(s),
            allowed={
                key
                for key, group in ACTIONS.items()
                if inside
                and (
                    s.director_id == u.pk
                    or s.rules[group] == "vote"
                    or (
                        s.rules[group] == "staff"
                        and set(m.roles) & {group, "deputy"}
                    )
                )
            },
            works=works[:80],
            pin=posts.filter(kind="pin", cartoon__in=works).first(),
            page_theme="scary" if s.scary else "default",
        )
        if prefs:
            ctx.update(
                blocked=prefs.blocked.filter(pk=pk).exists(),
                following=prefs.following.filter(pk=pk).exists(),
            )
        if inside:
            sections = {
                "team": "Команда",
                "polls": "Голосования",
                "works": "Мульты",
                "money": "Бюджет",
                "rules": "Правила",
                "log": "Журнал",
                "exit": "Выход",
            }
            if "style" in ctx["allowed"]:
                sections["style"] = "Оформление"
            current = request.GET.get("tab")
            ctx.update(
                sections=sections,
                current=current if current in sections else "team",
                emergency=not s.protected
                and (
                    not s.director
                    or max(s.since, s.director.last_login or s.since)
                    < timezone.now() - 60 * DAY
                    and not s.director.access_logs.filter(
                        last_seen__gt=timezone.now() - 60 * DAY
                    ).exists()
                ),
                electoral=not s.protected
                and s.rules["method"] == "vote"
                and (u == s.director or s.rules["rules"] == "vote")
                and not posts.filter(
                    kind="election", created__gt=timezone.now() - 7 * DAY
                ).exists(),
            )
            polls = list(
                posts.filter(
                    kind__in=["poll", "artist", "contest", "election"],
                    ends__isnull=False,
                )
            )
            for p in polls:
                p.counts = dict(Counter(p.data["votes"].values()))
                p.choice = p.data["votes"].get(str(u.pk))
                p.choices = [
                    (k, label, p.counts.get(k, 0))
                    for k, label in p.data.get("options", {}).items()
                ]
            ctx.update(
                form=Rules(initial=s.rules),
                polls=polls,
                results=posts.filter(
                    kind__in=["poll", "artist", "contest", "election"],
                    ends=None,
                )[:20],
                can_resign=(
                    not s.protected and members(s).filter(
                        candidate=True
                    ).exclude(user=u).exists()
                    if s.director_id == u.pk
                    else bool(m.roles or m.correspondent)
                ),
                can_artist=s.director_id == u.pk
                and not posts.filter(
                    kind="artist", created__gt=timezone.now() - 30 * DAY
                ).exists(),
                applications=s.seat_set.filter(state="apply"),
                log=posts.filter(kind="log")[:60],
                ledger=s.leafentry_set.select_related(
                    "actor_user"
                ).order_by("-pk")[:60],
                archive=s.cartoon_set.visible().filter(
                    in_album=False, is_draft=False
                ),
                mineworks=works.filter(author=u),
            )
            from .studio_display import prepare

            prepare([*polls, *ctx["results"], *ctx["log"]])
    from .studio_display import help_rules

    if "form" in ctx:
        help_rules(ctx["form"])
    return render(request, "cartoons/studios.html", ctx)
