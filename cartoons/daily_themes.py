"""Daily theme lifecycle and escrow. All mutations hold the clock lock."""
import random
from contextlib import contextmanager
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db import connection, transaction
from django.db.models import F, Sum
from django.utils import timezone

from . import leaves
from .models import (
    Cartoon, CartoonLike, DailyEntry, DailyTheme, DailyThemeClock, LeafEntry,
    SiteSettings,
)

MOSCOW = ZoneInfo("Europe/Moscow")
MAX_DONATION = 10**12


class ContestError(ValueError):
    pass


def day_at(now):
    return now.astimezone(MOSCOW).date()


def start_of(day):
    return datetime.combine(day, time.min, tzinfo=MOSCOW)


def current(now=None):
    return DailyTheme.objects.filter(
        day=day_at(now or timezone.now()), status=DailyTheme.SELECTED,
    ).first()


def base_fund():
    amount = SiteSettings.objects.filter(pk=1).values_list(
        "daily_theme_base_fund", flat=True,
    ).first()
    if amount is None:
        return SiteSettings.DEFAULT_DAILY_THEME_BASE_FUND
    return amount


def active_entry(cartoon):
    return DailyEntry.objects.filter(
        cartoon=cartoon, excluded=False, theme__settled_at__isnull=True,
    ).exists()


def clock_lock():
    if connection.vendor == "sqlite":
        # Acquire the writer lock before reading (SQLite has no row locks).
        updated = DailyThemeClock.objects.filter(pk=1).update(carry=F("carry"))
        if not updated:
            DailyThemeClock.objects.create(pk=1)
    else:
        DailyThemeClock.objects.get_or_create(pk=1)
    return DailyThemeClock.objects.select_for_update().get(pk=1)


def reserved():
    funds = DailyTheme.objects.filter(
        status__in=[DailyTheme.PENDING, DailyTheme.APPROVED,
                    DailyTheme.SELECTED], settled_at__isnull=True,
    ).aggregate(total=Sum("fund"))["total"] or 0
    carry = DailyThemeClock.objects.filter(pk=1).values_list(
        "carry", flat=True,
    ).first() or 0
    return funds + carry


def donate(theme, user, amount, key):
    if not 0 < amount <= MAX_DONATION:
        raise ContestError("Укажите положительную сумму листиков.")
    key = f"daily-donation:{key}"
    previous = LeafEntry.objects.filter(key=key).first()
    if previous:
        if (previous.owner_id == user.pk
                and previous.daily_theme_id == theme.pk
                and previous.amount == -amount):
            return
        raise ContestError("Эта форма уже была отправлена.")
    entry = leaves.transfer(
        user, -amount, "daily_donation", "Взнос на тему дня",
        daily_theme=theme, key=key,
    )
    if not entry:
        raise ContestError("Недостаточно листиков.")
    theme.fund += amount
    theme.save(update_fields=["fund"])


@transaction.atomic
def propose(user, title, amount, key):
    clock_lock()
    existing = DailyTheme.objects.filter(request_key=key).first()
    if existing:
        if existing.proposer_id != user.pk:
            raise ContestError("Эта форма уже была отправлена.")
        return existing
    title = title.strip()
    if not 1 <= len(title) <= 180 or not 0 <= amount <= MAX_DONATION:
        raise ContestError("Проверьте тему и сумму взноса.")
    theme = DailyTheme.objects.create(
        title=title, proposer=user, request_key=key,
    )
    if amount:
        donate(theme, user, amount, key)
    return theme


@transaction.atomic
def boost(user, pk, amount, key):
    clock_lock()
    theme = DailyTheme.objects.filter(
        pk=pk, status=DailyTheme.SELECTED,
    ).first()
    if not theme or theme.day != day_at(timezone.now()):
        raise ContestError("Повысить фонд можно только в день рисования.")
    donate(theme, user, amount, key)


@transaction.atomic
def review(pk, action):
    clock_lock()
    theme = DailyTheme.objects.get(pk=pk)
    if theme.status not in (DailyTheme.PENDING, DailyTheme.APPROVED):
        raise ContestError("Тема уже выбрана или отклонена.")
    if action == "approve":
        theme.status = DailyTheme.APPROVED
    elif action == "reject":
        for entry in theme.ledger.filter(kind="daily_donation").order_by("id"):
            if entry.owner_id:
                leaves.transfer(
                    entry.owner, -entry.amount, "daily_refund",
                    "Возврат взноса на тему дня", daily_theme=theme,
                    key=f"daily-refund:{entry.pk}",
                )
        theme.status = DailyTheme.REJECTED
    else:
        raise ContestError("Неизвестное действие.")
    theme.save(update_fields=["status"])


@transaction.atomic
def submit(user, pk, theme_pk):
    clock_lock()
    now = timezone.now()
    theme = current(now)
    if not theme or theme.pk != theme_pk:
        raise ContestError("Приём мультов на эту тему завершён.")
    cartoon = Cartoon.objects.select_for_update().get(pk=pk)
    if cartoon.author_id != user.pk:
        raise ContestError("Можно отправить только свой мульт.")
    if day_at(cartoon.created_at) != theme.day:
        raise ContestError("Мульт должен быть создан в день темы.")
    if cartoon.frame_count < 10:
        raise ContestError("Нужно не менее 10 кадров.")
    if theme.entries.filter(author=user).exists():
        raise ContestError("Вы уже отправили мульт на эту тему.")
    DailyEntry.objects.create(theme=theme, cartoon=cartoon, author=user)


@transaction.atomic
def exclude(pk):
    clock_lock()
    entry = DailyEntry.objects.select_related("theme").get(pk=pk)
    if day_at(timezone.now()) >= entry.theme.day + timedelta(days=2):
        raise ContestError("Голосование завершено, исключить мульт нельзя.")
    entry.excluded = True
    entry.save(update_fields=["excluded"])


def eligible_votes(entry, end):
    if not entry.author_id or not entry.cartoon_id:
        return 0
    return CartoonLike.objects.filter(
        cartoon_id=entry.cartoon_id, created_at__gte=entry.submitted,
        created_at__lt=end, user__isnull=False,
    ).exclude(user_id=entry.author_id).count()


def distribute(fund, entries):
    """Integer largest-remainder allocation, stable ties by entry id."""
    total = sum(entry.votes for entry in entries)
    if not total:
        return False
    remaining = fund
    remainders = []
    for entry in entries:
        entry.prize, remainder = divmod(fund * entry.votes, total)
        remaining -= entry.prize
        remainders.append((remainder, entry.pk, entry))
    for _, _, entry in sorted(remainders, key=lambda x: (-x[0], x[1]))[
        :remaining
    ]:
        entry.prize += 1
    return True


def settle_due(clock, now):
    today = day_at(now)
    previous_carry = clock.carry
    themes = DailyTheme.objects.filter(
        status=DailyTheme.SELECTED, settled_at__isnull=True,
        day__lte=today - timedelta(days=2),
    ).order_by("day")
    for theme in themes:
        end = start_of(theme.day + timedelta(days=2))
        entries = list(theme.entries.filter(
            excluded=False, cartoon__isnull=False, author__isnull=False,
            cartoon__author_id=F("author_id"), cartoon__frame_count__gte=10,
        ).order_by("pk"))
        for entry in entries:
            entry.votes = eligible_votes(entry, end)
        if distribute(theme.fund, entries):
            # User locks are acquired in the same order across payouts.
            for entry in sorted(entries, key=lambda item: item.author_id):
                if entry.prize and entry.cartoon.studio_id:
                    LeafEntry.objects.create(
                        studio_id=entry.cartoon.studio_id,
                        amount=entry.prize, kind="daily_prize",
                        reason="Приз за тему дня", daily_theme=theme,
                        cartoon_id=entry.cartoon_id,
                        key=f"daily-prize:{entry.pk}",
                    )
                elif entry.prize:
                    leaves.transfer(
                        entry.author, entry.prize, "daily_prize",
                        "Приз за тему дня", daily_theme=theme,
                        cartoon_id=entry.cartoon_id,
                        key=f"daily-prize:{entry.pk}",
                    )
            DailyEntry.objects.bulk_update(entries, ["votes", "prize"])
        else:
            clock.carry += theme.fund
            theme.carried_out = True
        theme.settled_at = now
        theme.save(update_fields=["settled_at", "carried_out"])
    if clock.carry != previous_carry:
        clock.save(update_fields=["carry"])


@transaction.atomic
def advance():
    clock = clock_lock()
    now = timezone.now()
    settle_due(clock, now)
    today = day_at(now)
    if clock.last_day is not None and clock.last_day >= today:
        return
    candidates = list(DailyTheme.objects.filter(
        status=DailyTheme.APPROVED,
    ).values_list("pk", flat=True))
    if candidates:
        theme = DailyTheme.objects.get(pk=random.choice(candidates))
        theme.day = today
        theme.status = DailyTheme.SELECTED
        theme.fund += base_fund() + clock.carry
        theme.save(update_fields=["day", "status", "fund"])
        clock.carry = 0
    clock.last_day = today
    clock.save(update_fields=["last_day", "carry"])


@contextmanager
def before_like(cartoon):
    # Freeze overdue results before an ordinary unlike can erase a vote.
    if not DailyEntry.objects.filter(
        cartoon=cartoon, theme__settled_at__isnull=True, excluded=False,
    ).exists():
        yield
        return
    with transaction.atomic():
        clock = clock_lock()
        settle_due(clock, timezone.now())
        yield
