"""Paid promotion with a serialized slot and an immutable bid history."""
from datetime import timedelta

from django.db import connection, transaction
from django.db.models import Case, F, IntegerField, Value, When
from django.utils import timezone

from . import leaves
from .models import Cartoon, TrumpBid, TrumpSlot

MAX_BID = 10**12
DURATION = timedelta(hours=12)


class BidError(ValueError):
    pass


def lock_slot():
    if connection.vendor == "sqlite":
        updated = TrumpSlot.objects.filter(pk=1).update(
            current=F("current"),
        )
        if not updated:
            TrumpSlot.objects.create(pk=1)
    else:
        TrumpSlot.objects.get_or_create(pk=1)
    return TrumpSlot.objects.select_for_update().get(pk=1)


def active(now=None, slot=None):
    now = now or timezone.now()
    if slot is None:
        slot = TrumpSlot.objects.filter(pk=1).first()
    pk = slot.current_id if slot else None
    while pk:
        bid = TrumpBid.objects.filter(pk=pk).first()
        if not bid or bid.expires_at <= now:
            return None
        if not bid.removed_at and bid.cartoon_id:
            return bid
        pk = bid.previous_id
    return None


def minimum(bid):
    return bid.amount + 1 if bid else 1


@transaction.atomic
def purchase(user, cartoon_id, amount, key):
    slot = lock_slot()
    previous = TrumpBid.objects.filter(request_key=key).first()
    if previous:
        if (previous.buyer_id == user.pk
                and previous.cartoon_id == cartoon_id
                and previous.amount == amount):
            return previous
        raise BidError("Эта заявка уже использована. Обновите страницу.")
    now = timezone.now()
    current = active(now, slot)
    if not minimum(current) <= amount <= MAX_BID:
        raise BidError("Ставка слишком мала или превышает допустимый предел.")
    cartoon = Cartoon.objects.visible().select_for_update().only(
        "pk", "title",
    ).filter(pk=cartoon_id).first()
    if cartoon is None:
        raise BidError("Мульт не найден.")
    charge = leaves.transfer(
        user, -amount, "trump", "Оплата козырного места",
        cartoon=cartoon, key=f"trump:{key}",
    )
    if not charge:
        raise BidError("Недостаточно листиков.")
    bid = TrumpBid.objects.create(
        buyer=user, cartoon=cartoon, cartoon_title=cartoon.title,
        amount=amount, purchased_at=now, expires_at=now + DURATION,
        previous=current, request_key=key, payment=charge,
    )
    slot.current = bid
    slot.save(update_fields=["current"])
    return bid


@transaction.atomic
def remove(user, pk):
    if not user.is_active or not user.is_staff:
        raise PermissionError
    slot = lock_slot()
    now = timezone.now()
    current = active(now, slot)
    if not current or current.pk != pk:
        raise BidError("Место уже изменилось. Обновите страницу.")
    # Do not restore the same offending cartoon from an earlier bid.
    TrumpBid.objects.filter(
        cartoon_id=current.cartoon_id, expires_at__gt=now,
        removed_at__isnull=True,
    ).update(removed_at=now, removed_by=user)
    slot.current = active(now, slot)
    slot.save(update_fields=["current"])


def prioritize(queryset, bid):
    if not bid:
        return queryset
    order = queryset.query.order_by
    return queryset.annotate(
        is_trump=Case(
            When(pk=bid.cartoon_id, then=Value(1)),
            default=Value(0), output_field=IntegerField(),
        ),
    ).order_by("-is_trump", *order, "-pk")
