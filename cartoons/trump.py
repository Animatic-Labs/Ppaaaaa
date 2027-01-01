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


def lock_slot(single):
    slot_id = 2 if single else 1
    if connection.vendor == "sqlite":
        updated = TrumpSlot.objects.filter(pk=slot_id).update(
            current=F("current"),
        )
        if not updated:
            TrumpSlot.objects.create(pk=slot_id)
    else:
        TrumpSlot.objects.get_or_create(pk=slot_id)
    return TrumpSlot.objects.select_for_update().get(pk=slot_id)


def active(now=None, slot=None, *, single=False):
    slot_id = 2 if single else 1
    now = now or timezone.now()
    if slot is None:
        slot = TrumpSlot.objects.filter(pk=slot_id).first()
    pk = slot.current_id if slot else None
    while pk:
        bid = TrumpBid.objects.filter(pk=pk).first()
        if not bid or bid.expires_at <= now:
            return None
        if not bid.removed_at and bid.cartoon_id:
            if not bid.single or Cartoon.objects.filter(
                pk=bid.cartoon_id, frame_count=1,
            ).exists():
                return bid
        pk = bid.previous_id
    return None


def minimum(bid):
    return bid.amount + 1 if bid else 1


@transaction.atomic
def purchase(user, cartoon_id, amount, key, *, single=False, studio=None):
    slot = lock_slot(single)
    previous = TrumpBid.objects.filter(request_key=key).first()
    if previous:
        if (previous.buyer_id == user.pk
                and previous.cartoon_id == cartoon_id
                and previous.single == single
                and previous.amount == amount):
            return previous
        raise BidError("Эта заявка уже использована. Обновите страницу.")
    now = timezone.now()
    current = active(now, slot)
    if not minimum(current) <= amount <= MAX_BID:
        raise BidError("Ставка слишком мала или превышает допустимый предел.")
    cartoon = Cartoon.objects.visible().select_for_update().only(
        "pk", "title", "frame_count",
    ).filter(pk=cartoon_id).first()
    if cartoon is None:
        raise BidError("Мульт не найден.")
    if single and cartoon.frame_count != 1:
        raise BidError("Для этого места нужен мульт с одним кадром.")
    if studio:
        from .studios import spend
        charge = spend(
            studio, user, amount, "trump", cartoon, f"trump:{key}",
        )
    else:
        charge = leaves.transfer(
            user, -amount, "trump", "Оплата козырного места",
            cartoon=cartoon, key=f"trump:{key}",
        )
    if not charge:
        raise BidError("Недостаточно листиков.")
    bid = TrumpBid.objects.create(
        buyer=user, cartoon=cartoon, cartoon_title=cartoon.title,
        amount=amount, purchased_at=now, expires_at=now + DURATION,
        single=single, previous=current, request_key=key, payment=charge,
    )
    slot.current = bid
    slot.save(update_fields=["current"])
    return bid


@transaction.atomic
def remove(user, pk, *, single=False):
    if not user.is_active or not user.is_staff:
        raise PermissionError
    slot = lock_slot(single)
    now = timezone.now()
    current = active(now, slot)
    if not current or current.pk != pk:
        raise BidError("Место уже изменилось. Обновите страницу.")
    # Do not restore the same offending cartoon from an earlier bid.
    TrumpBid.objects.filter(
        cartoon_id=current.cartoon_id, expires_at__gt=now,
        single=single, removed_at__isnull=True,
    ).update(removed_at=now, removed_by=user)
    slot.current = active(now, slot)
    slot.save(update_fields=["current"])


def prioritize(queryset, bid, *, single=False):
    if single:
        special = active(single=True)
        if bid:
            queryset = queryset.annotate(
                regular_trump=Case(
                    When(pk=bid.cartoon_id, then=Value(True)),
                    default=Value(False),
                ),
            )
        if not special:
            return queryset
        bid = special
        queryset = queryset.annotate(single_trump=Case(
            When(pk=bid.cartoon_id, then=Value(True)),
            default=Value(False),
        ))
    if not bid:
        return queryset
    order = queryset.query.order_by
    return queryset.annotate(
        is_trump=Case(
            When(pk=bid.cartoon_id, then=Value(1)),
            default=Value(0), output_field=IntegerField(),
        ),
    ).order_by("-is_trump", *order, "-pk")
