"""Replay changes between runs, including likes ageing out of the week."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from heapq import heappop, heappush

from django.contrib.auth.models import User
from django.db import connection, transaction
from django.db.models import F
from django.db.models.signals import pre_delete
from django.dispatch import receiver
from django.utils import timezone

from . import leaves
from .models import Cartoon, CartoonLike, RemovedRankItem, WeeklyClock

DAY = timedelta(days=1)
WEEK = 7 * DAY


@receiver(pre_delete, sender=Cartoon)
@receiver(pre_delete, sender=CartoonLike)
def remember_removal(sender, instance, using, **kwargs):
    like = sender is CartoonLike
    RemovedRankItem.objects.using(using).create(
        author_id=None if like else instance.author_id,
        title="" if like else instance.title,
        cartoon_id=instance.cartoon_id if like else instance.pk,
        is_like=like, created=instance.created_at, removed=timezone.now(),
    )


def timeline(begin, end, removed):
    dates = dict(Cartoon.objects.filter(
        created_at__lte=end,
    ).values_list("pk", "created_at"))
    changes = defaultdict(set)
    scores = defaultdict(Counter)
    changes[begin]
    changes[end]

    def like(pk, created, deleted):
        stop = min(deleted, created + WEEK)
        if stop <= begin or stop <= created:
            return
        start = max(begin, created)
        scores[start][pk] += 1
        changes[start].add(pk)
        if stop <= end:
            scores[stop][pk] -= 1
            changes[stop].add(pk)

    likes = CartoonLike.objects.filter(
        created_at__gt=begin - WEEK, created_at__lte=end,
    ).values_list("cartoon_id", "created_at")
    for pk, created in likes.iterator():
        like(pk, created, end + DAY)
    gone = defaultdict(set)
    for row in removed:
        pk = row.cartoon_id
        if row.is_like:
            like(pk, row.created, row.removed)
        elif row.removed > begin:
            dates[pk] = row.created
            gone[row.removed].add(pk)
            changes[row.removed].add(pk)
    for pk, created in dates.items():
        changes[max(created, begin)].add(pk)

    heap = []
    counts = Counter()
    current = {}
    for at in sorted(changes):
        counts.update(scores[at])
        for pk in changes[at]:
            if pk in gone[at]:
                dates.pop(pk, None)
                current.pop(pk, None)
            elif pk in dates:
                rank = (-counts[pk], -dates[pk].timestamp(), -pk)
                current[pk] = rank
                heappush(heap, rank)
        top = []
        while heap and len(top) < 10:
            rank = heappop(heap)
            if current.get(-rank[2]) is rank:
                top.append(rank)
        for rank in top:
            heappush(heap, rank)
        yield at, {-rank[2] for rank in top}


@transaction.atomic
def settle():
    if connection.vendor == "sqlite":
        WeeklyClock.objects.filter(pk=1).update(checked=F("checked"))
    clock, _ = WeeklyClock.objects.select_for_update().get_or_create(pk=1)
    end = timezone.now()
    if end <= clock.checked:
        return
    removed = list(RemovedRankItem.objects.filter(removed__lte=end))
    deleted = {r.cartoon_id: r for r in removed if not r.is_like}
    starts = {int(k): datetime.fromisoformat(v)
              for k, v in clock.starts.items()}
    for at, top in timeline(clock.checked, end, removed):
        for pk, start in starts.items():
            if at - start < DAY:
                continue
            item = Cartoon.objects.select_related("author").filter(
                pk=pk,
            ).first()
            info = item or deleted.get(pk)
            author = item.author if item else None
            if not item and info and info.author_id:
                author = User.objects.filter(pk=info.author_id).first()
            while at - start >= DAY:
                start += DAY
                if author:
                    leaves.transfer(
                        author, 100, "weekly", info.title, cartoon=item,
                        key=f"weekly:{pk}:{start.isoformat()}",
                    )
            starts[pk] = start
        starts = {pk: starts.get(pk, at) for pk in top}
    clock.starts = {str(k): v.isoformat() for k, v in starts.items()}
    clock.checked = end
    clock.save()
    RemovedRankItem.objects.filter(pk__in=[r.pk for r in removed]).delete()
