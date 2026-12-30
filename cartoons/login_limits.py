"""Short windows shared by both password forms and all Django workers."""
from datetime import timedelta

from axes.helpers import get_client_ip_address
from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.auth.signals import user_login_failed
from django.db import transaction
from django.dispatch import receiver
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .models import RateLimitEvent, RateLimitLock

WINDOW = timedelta(minutes=10)


def source(request):
    ip = get_client_ip_address(request)
    if ip:
        return salted_hmac("login-ip", ip, algorithm="sha256").hexdigest()


def blocked(request):
    ip = source(request)
    return bool(
        settings.LOGIN_IP_LIMIT_ENABLED and ip
        and RateLimitEvent.objects.filter(
            key="login-block:" + ip, created_at__gt=timezone.now() - WINDOW
        ).exists()
    )


def record(key, now):
    events = RateLimitEvent.objects
    events.create(key=key, created_at=now)
    return events.filter(key=key, created_at__gt=now - WINDOW).count()


def lock(key):
    slot = int(key[:2], 16)
    RateLimitLock.objects.get_or_create(slot=slot)
    RateLimitLock.objects.select_for_update().get(slot=slot)


@receiver(user_login_failed, dispatch_uid="cartoons.password_failure")
@transaction.atomic
def failed(sender, credentials, request=None, **kwargs):
    if not getattr(request, "count_password", False):
        return
    request.count_password = False
    from .security_events import record as audit
    audit("login_failed", request=request)
    ip = source(request)
    if not ip:
        return
    now = timezone.now()
    events = RateLimitEvent.objects
    expired = events.filter(
        key__startswith="login-", created_at__lte=now - WINDOW
    ).values_list("pk", flat=True)[:100]
    events.filter(pk__in=list(expired)).delete()
    if settings.LOGIN_IP_LIMIT_ENABLED:
        lock(ip)
        if not blocked(request) and record("login-ip:" + ip, now) >= 20:
            events.create(key="login-block:" + ip, created_at=now)
    user = User.objects.select_for_update().filter(
        username=credentials.get("username"), is_active=True,
        is_superuser=True, is_staff=True,
    ).first()
    if not user:
        return
    prefix = f"login-owner:{user.pk}:"
    sent = f"login-sent:{user.pk}"
    recent = events.filter(created_at__gt=now - WINDOW)
    if recent.filter(key=sent).exists():
        return
    if recent.filter(key=prefix + ip).count() >= 10:
        return
    events.create(key=prefix + ip, created_at=now)
    errors = recent.filter(key__startswith=prefix)
    if errors.count() >= 10 and errors.values("key").distinct().count() >= 3:
        from .security_notices import alert

        events.create(key=sent, created_at=now)
        alert("distributed", user, request)
