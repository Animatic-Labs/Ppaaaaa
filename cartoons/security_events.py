"""Журнал с явным списком типов, без сериализации запросов и моделей."""

from contextvars import ContextVar
from uuid import uuid4

from django.conf import settings

from django.db import transaction
from django.db.models import F
from django.db.models.functions import Greatest
from django.urls import Resolver404, resolve
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .models import SecurityEvent
from .staff_sessions import address, device

CURRENT = ContextVar("security_request", default=None)
LABELS = {
    "login": "Вход в аккаунт",
    "login_failed": "Ошибка входа",
    "locked": "Блокировка входа",
    "distributed": "Ошибки входа с разных IP",
    "logout": "Выход из аккаунта",
    "admin_open": "Выполнен вход в панель администратора",
    "admin_close": "Выход из админки",
    "admin_expired": "Истёк срок административного доступа",
    "denied": "Отказ в доступе",
    "error": "Ошибка обработки запроса",
    "session_revoked": "Отозван сеанс",
    "others_revoked": "Отозваны другие сеансы",
    "recovery": "Использован резервный код",
    "password": "Изменён пароль",
    "email": "Изменена почта администратора",
    "factor_enabled": "Включена двухфакторная аутентификация",
    "factor_replaced": "Подключено новое приложение двухфакторной защиты",
    "factor_disabled": "Отключена двухфакторная аутентификация",
    "factor_reset": "Администратор сбросил двухфакторную защиту",
    "codes": "Перевыпущены резервные коды",
    "factor_failed": "Ошибка проверки второго фактора",
    "roles": "Изменены права аккаунта",
    "owner_created": "Создан суперпользователь",
    "settings": "Изменены настройки сайта",
    "cartoon_deleted": "Удалён мульт",
    "comment_deleted": "Удалён комментарий",
    "mute": "Выдан мут",
    "mute_changed": "Заменён мут",
    "unmute": "Снят мут",
    "admin_change": "Изменение в админке",
}
ADMIN = {
    "roles",
    "owner_created",
    "settings",
    "cartoon_deleted",
    "comment_deleted",
    "mute",
    "mute_changed",
    "unmute",
    "admin_change",
}
FAILURES = {"login_failed", "factor_failed", "denied", "locked", "error"}
FIELDS = {
    "is_active",
    "is_staff",
    "is_superuser",
    "groups",
    "user_permissions",
    "password",
    "email",
    "daily_theme_base_fund",
    "default_avatar_gif",
    "is_troll",
    "permissions",
    "count",
    "action",
    "expires_at",
}
TARGETS = {
    "user",
    "group",
    "sitesettings",
    "cartoon",
    "comment",
    "session",
    "bannedidentifier",
    "accountaccesslog",
    "system",
}


def current():
    return CURRENT.get()


def context(request):
    if request is None:
        return uuid4()
    if not hasattr(request, "security_id"):
        request.security_id = uuid4()
    return request.security_id


def device_label(request):
    return device(request.META.get("HTTP_USER_AGENT", "")) if request else ""


@transaction.atomic
def record(
    kind,
    user=None,
    *,
    target="user",
    pk=None,
    changes=None,
    request=None,
    log_id=None,
    bucket=None
):
    if kind not in LABELS or target not in TARGETS:
        raise ValueError("Неизвестный тип события")
    request = request or current()
    actor = getattr(request, "user", None)
    actor_id = actor.pk if actor and actor.is_authenticated else None
    if kind in {"login", "logout", "admin_open", "recovery"} and user:
        actor_id = user.pk
    if user:
        pk = user.pk
    now = timezone.now()
    ip = address(request) if request else None
    fields = {
        key: (
            value
            if type(value) in (bool, int) and key not in {"password", "email"}
            else True
        )
        for key, value in (changes or {}).items()
        if key in FIELDS
    }
    outcome = "success"
    if kind in FAILURES or kind == "distributed":
        outcome = "error" if kind == "error" else "denied"
        if bucket is None:
            slot = int(now.timestamp()) // 300
            key = str((kind, actor_id, pk, ip, slot))
            bucket = salted_hmac("security-event", key).hexdigest()
    data = dict(
        category="admin" if kind in ADMIN else "security",
        event_type=kind,
        actor_id=actor_id,
        target_type=target,
        target_id=pk,
        outcome=outcome,
        ip_address=ip,
        request_id=context(request),
        changes=fields,
        occurred_at=now,
        last_at=now,
        log_entry_id=log_id,
    )
    if bucket is None:
        return SecurityEvent.objects.create(**data)
    event, created = SecurityEvent.objects.get_or_create(
        bucket=bucket, defaults=data
    )
    if not created:
        SecurityEvent.objects.filter(pk=event.pk).update(
            count=F("count") + 1, last_at=Greatest("last_at", now)
        )
        event.refresh_from_db()
    return event


@transaction.atomic
def notify(user, kind, *, request=None, changes=None, previous=None):
    from .security_notices import enqueue

    request = request or current()
    if kind == "roles" and request is not None:
        existing = SecurityEvent.objects.filter(
            request_id=context(request), event_type=kind, target_id=user.pk,
        ).first()
        if existing:
            for key, value in (changes or {}).items():
                if key in FIELDS and type(value) is bool:
                    existing.changes[key] = value
            existing.save(update_fields=["changes"])
            return existing
    event = record(kind, user, request=request, changes=changes)
    if previous:
        enqueue(event, previous, "previous", request)
    if user.email and user.is_active:
        enqueue(event, user.email, "account", request)
    admin = getattr(settings, "ADMIN_EMAIL", "")
    if admin and (
        (kind in {"admin_open", "factor_reset"} and not user.email)
        or (
            kind in {"roles", "owner_created"}
            and (
                not user.is_active or admin.casefold() != user.email.casefold()
            )
        )
    ):
        enqueue(event, admin, "administrator", request)
    return event


def password_form(request):
    if request.method != "POST":
        return False
    try:
        match = resolve(request.path_info)
    except Resolver404:
        return False
    return match.url_name in {"password_change", "auth_user_password_change"}


def track(get_response):
    def middleware(request):
        token = CURRENT.set(request)
        try:
            if password_form(request):
                with transaction.atomic():
                    response = get_response(request)
                    if response.status_code >= 500:
                        transaction.set_rollback(True)
            else:
                response = get_response(request)
            if response.status_code in (401, 403):
                record("denied", target="system")
            elif response.status_code >= 500:
                record("error", target="system")
            return response
        finally:
            CURRENT.reset(token)
            if not transaction.get_connection().in_atomic_block:
                from .security_cleanup import maintain

                maintain()

    return middleware
