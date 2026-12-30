"""Очередь писем о безопасности. Не используем Host и тело запроса."""

import base64
import json
import logging
import uuid
from datetime import timedelta
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from django.conf import settings
from django.core.mail import EmailMessage, get_connection
from django.core.validators import validate_email
from django.db import models, transaction
from django.db.models import F
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .models import RateLimitLock, SecurityNotice
from .security_events import LABELS, current, device_label, record

logger = logging.getLogger(__name__)
DAY = timedelta(days=1)
WINDOW = timedelta(minutes=30)
RETRIES = (5, 15, 60)


def cipher():
    key = salted_hmac("notice-address-v1", "destination", algorithm="sha256")
    return Fernet(base64.urlsafe_b64encode(key.digest()))


def enqueue(event, recipient, recipient_type, request=None, due=None):
    if not recipient:
        return
    now = timezone.now()
    payload = json.dumps([recipient, device_label(request)]).encode()
    notice, created = SecurityNotice.objects.get_or_create(
        dedup_key=f"{event.pk}:{recipient_type}",
        defaults=dict(
            event=event,
            kind=event.event_type,
            recipient_type=recipient_type,
            destination=cipher().encrypt(payload).decode(),
            next_attempt_at=due or now,
        ),
    )
    sent = getattr(request, "security_callbacks", 0)
    if created and (not due or due <= now) and sent < 3:
        if request is not None:
            request.security_callbacks = sent + 1
        transaction.on_commit(lambda: deliver(notice.pk), robust=True)
    return notice


@transaction.atomic
def alert(kind, user=None, request=None):
    """Первое письмо сразу, следующие обращения попадают в одну сводку."""
    request = request or current()
    uid = user.pk if user else None
    recipient = getattr(settings, "ADMIN_EMAIL", "")
    if kind == "distributed" and user and user.email and user.is_active:
        recipient = user.email
    elif not recipient and user and user.is_superuser and user.is_active:
        recipient = user.email
    scope = f"{kind}:{uid}"
    slot = int(salted_hmac("alerts", scope).hexdigest()[:2], 16)
    RateLimitLock.objects.get_or_create(slot=slot)
    RateLimitLock.objects.select_for_update().get(slot=slot)
    notices = SecurityNotice.objects.filter(
        kind=kind, event__target_id=uid, recipient_type="alert"
    )
    pending = (
        notices.select_for_update()
        .filter(status="pending", attempts=0)
        .first()
    )
    last = notices.order_by("-pk").first()
    due = None
    if pending:
        bucket = pending.event.bucket
    else:
        bucket = uuid.uuid4().hex
        if last:
            due = (last.sent_at or last.created_at) + WINDOW
    if not recipient:
        bucket = None
    event = record(kind, user, request=request, bucket=bucket)
    if not pending and recipient:
        enqueue(event, recipient, "alert", request, due)


def security_url():
    url = urlsplit(getattr(settings, "SITE_URL", ""))
    if url.scheme == "https" and url.hostname and not url.username:
        return "https://" + url.netloc + reverse("security")
    return ""


def send(recipient, subject, body):
    validate_email(recipient)
    if settings.EMAIL_BACKEND in {
        "django.core.mail.backends.console.EmailBackend",
        "django.core.mail.backends.filebased.EmailBackend",
        "django.core.mail.backends.dummy.EmailBackend",
    }:
        raise RuntimeError("Нужен безопасный почтовый backend")
    connection = get_connection(timeout=4)
    message = EmailMessage(
        subject,
        body,
        settings.DEFAULT_FROM_EMAIL,
        [recipient],
        connection=connection,
    )
    if message.send() != 1:
        raise RuntimeError("Почтовый сервер не принял сообщение")


def send_notice(notice):
    recipient, device = json.loads(
        cipher().decrypt(notice.destination.encode()).decode()
    )
    event = notice.event
    title = LABELS[notice.kind]
    lines = [title, event.occurred_at.strftime("%d.%m.%Y %H:%M UTC")]
    if event.count > 1:
        lines.append(f"Событий - {event.count}")
        lines.append(event.last_at.strftime("До %d.%m.%Y %H:%M UTC"))
    if event.ip_address and notice.kind not in {"locked", "distributed"}:
        lines.append(f"IP - {event.ip_address}")
    if device:
        lines.append(device)
    if notice.kind == "admin_open":
        lines.append("Не удалось определить, новое ли это устройство.")
    lines.append("Если это были не вы, проверьте настройки безопасности.")
    lines.append(security_url())
    send(recipient, "Ппааааа - " + title, "\n".join(lines))


def deliver(pk):
    now = timezone.now()
    rows = SecurityNotice.objects.filter(pk=pk)
    # CAS выдаёт одному обработчику аренду на пять минут.
    claimed = rows.filter(
        status__in=["pending", "sending"],
        next_attempt_at__lte=now,
        created_at__gt=now - DAY,
        attempts__lt=4,
    ).update(
        status="sending",
        attempts=F("attempts") + 1,
        next_attempt_at=now + timedelta(minutes=5),
    )
    if not claimed:
        return False
    notice = rows.select_related("event").get()
    mine = rows.filter(status="sending", attempts=notice.attempts)
    try:
        send_notice(notice)
    except Exception:
        logger.warning("Security mail failed, notice=%s", pk)
        if notice.attempts > len(RETRIES):
            mine.update(status="failed", destination="")
        else:
            delay = timedelta(minutes=RETRIES[notice.attempts - 1])
            mine.update(
                status="pending", next_attempt_at=timezone.now() + delay
            )
        return False
    mine.update(status="sent", sent_at=timezone.now(), destination="")
    return True


def process(limit):
    now = timezone.now()
    due = SecurityNotice.objects.filter(
        status__in=["pending", "sending"], next_attempt_at__lte=now
    ).order_by("next_attempt_at", "pk")
    ids = list(due.values_list("pk", flat=True)[:limit])
    for pk in ids:
        SecurityNotice.objects.filter(
            pk=pk, status__in=["pending", "sending"], next_attempt_at__lte=now
        ).filter(
            models.Q(created_at__lte=now - DAY) | models.Q(attempts__gte=4)
        ).update(
            status="failed", destination=""
        )
        deliver(pk)
    return len(ids)
