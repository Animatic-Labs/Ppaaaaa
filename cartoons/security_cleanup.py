"""Пакетная очистка и резервный запуск без планировщика."""

import logging
import time
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import (
    RateLimitEvent,
    RateLimitLock,
    SecurityEvent,
    SecurityNotice,
    StaffSession,
)

logger = logging.getLogger(__name__)
_next = 0


@transaction.atomic
def cleanup(limit, dry_run=False):
    now = timezone.now()
    day = timedelta(days=1)
    results = {}
    sets = {
        "addresses": SecurityNotice.objects.filter(
            created_at__lte=now - day,
        ).exclude(destination=""),
        "notices": SecurityNotice.objects.filter(
            created_at__lte=now - 7 * day
        ),
        "sessions": StaffSession.objects.filter(
            Q(revoked_at__lte=now - 7 * day) | Q(expires_at__lte=now - 7 * day)
        ),
        "counters": RateLimitEvent.objects.filter(
            key__startswith="login-",
            created_at__lte=now - timedelta(minutes=10),
        ),
    }
    for kind, days in [("admin", 180), ("security", 90)]:
        sets[kind] = SecurityEvent.objects.filter(
            category=kind,
            last_at__lte=now - days * day,
        ).exclude(securitynotice__isnull=False)
    for name, rows in sets.items():
        if dry_run:
            results[name] = rows.count()
            continue
        ids = list(rows.order_by("pk").values_list("pk", flat=True)[:limit])
        selected = rows.filter(pk__in=ids)
        if name == "addresses":
            results[name] = selected.update(destination="", status="failed")
        else:
            results[name] = selected.delete()[0]
    return results


@transaction.atomic
def reserve():
    key = "security-maintenance"
    RateLimitLock.objects.get_or_create(slot=256)
    RateLimitLock.objects.select_for_update().get(slot=256)
    previous = RateLimitEvent.objects.filter(key=key)
    if previous.filter(
        created_at__gt=timezone.now() - timedelta(minutes=1)
    ).exists():
        return False
    previous.delete()
    RateLimitEvent.objects.create(key=key)
    return True


def maintain():
    global _next
    if settings.SECURITY_CRON_ENABLED or time.monotonic() < _next:
        return
    _next = time.monotonic() + 60
    try:
        if reserve():
            from .security_notices import process

            process(1)
            cleanup(25)
    except Exception:
        logger.error("Security maintenance failed")
