"""Серверный учёт сеансов для строгого режима персонала."""

from datetime import timedelta
from ipaddress import ip_address

from axes.helpers import get_client_ip_address
from django.contrib.auth.signals import user_logged_out
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.dispatch import receiver
from django.utils import timezone

from .models import SecondFactor, StaffSession

IDLE = timedelta(minutes=30)
MAXIMUM = timedelta(hours=8)
FRESH = timedelta(minutes=5)
MINUTE = timedelta(minutes=1)


def address(request):
    try:
        return str(ip_address(get_client_ip_address(request)))
    except ValueError:
        return None


def device(agent):
    browser = next(
        (
            name
            for token, name in (
                ("Edg/", "Edge"),
                ("Firefox/", "Firefox"),
                ("Chrome/", "Chrome"),
                ("Safari/", "Safari"),
            )
            if token in agent
        ),
        "Неизвестный браузер",
    )
    system = next(
        (
            name
            for token, name in (
                ("Windows", "Windows"),
                ("Android", "Android"),
                ("iPhone", "iOS"),
                ("iPad", "iPadOS"),
                ("Macintosh", "macOS"),
                ("Linux", "Linux"),
            )
            if token in agent
        ),
        "Неизвестная ОС",
    )
    return f"{browser} · {system}"


def method(code):
    return "totp" if len(code.strip()) == 6 else "recovery"


def fresh(at, now):
    return at is not None and timedelta(0) <= now - at < FRESH


def deadline(row):
    if row.admin_started_at and row.admin_last_seen_at:
        return min(
            row.admin_started_at + MAXIMUM, row.admin_last_seen_at + IDLE
        )
    return row.created_at


def active(user, now):
    return StaffSession.objects.filter(
        user=user, revoked_at=None, expires_at__gt=now
    )


@receiver(user_logged_out, dispatch_uid="cartoons.end_staff_session")
def finish(sender, request, user, **kwargs):
    if request is not None and request.session.get("staff_id"):
        StaffSession.objects.filter(
            pk=request.session["staff_id"], revoked_at=None
        ).update(revoked_at=timezone.now())


@transaction.atomic
def begin(request, user, factor, how):
    if (
        not SecondFactor.objects.select_for_update()
        .filter(user=user, pk=factor.pk, revision=factor.revision)
        .exists()
    ):
        raise PermissionDenied
    now = timezone.now()
    # Смена фактора или набора резервных кодов отзывает прежние записи.
    active(user, now).exclude(factor_revision=factor.revision).update(
        revoked_at=now
    )
    finish(None, request, user)
    row = StaffSession.objects.create(
        user=user,
        last_seen_at=now,
        verified_at=now,
        created_at=now,
        expires_at=request.session.get_expiry_date(),
        ip_address=address(request),
        method=how,
        user_agent=request.META.get("HTTP_USER_AGENT", "")[:255],
        factor_revision=factor.revision,
    )
    request.session["staff_id"] = str(row.pk)


def load(request, factor):
    now = timezone.now()
    rows = active(request.user, now).filter(
        pk=request.session.get("staff_id"), factor_revision=factor.revision
    )
    row = rows.first()
    if not row:
        return False
    if row.admin_last_seen_at and deadline(row) <= now:
        with transaction.atomic():
            from .security_events import record

            changed = rows.filter(
                admin_started_at=row.admin_started_at,
                admin_last_seen_at=row.admin_last_seen_at,
            ).update(admin_last_seen_at=None, confirmed_at=None)
            if changed:
                record("admin_expired", request.user)
            row.refresh_from_db()
            if row.revoked_at:
                return False
    if now - row.last_seen_at >= MINUTE:
        updated = rows.filter(last_seen_at=row.last_seen_at).update(
            last_seen_at=now, ip_address=address(request)
        )
        if not updated and not rows.exists():
            return False
    request.staff_session = row
    return True


def devices(request):
    current = getattr(request, "staff_session", None)
    if not current:
        return []
    now = timezone.now()
    rows = (
        active(request.user, now)
        .filter(factor_revision=current.factor_revision)
        .order_by("-last_seen_at")
    )
    for row in rows:
        row.device = device(row.user_agent)
        row.current = row.pk == current.pk
        row.open = deadline(row) > now
    return rows


def locked(request, *, checking_code=False):
    current = getattr(request, "staff_session", None)
    if current:
        # Как при reset_2fa, сначала блокируем фактор, потом сеанс.
        if (
            checking_code
            and not SecondFactor.objects.select_for_update()
            .filter(user=request.user, revision=current.factor_revision)
            .exists()
        ):
            raise PermissionDenied
        row = (
            active(request.user, timezone.now())
            .select_for_update()
            .filter(pk=current.pk, factor_revision=current.factor_revision)
            .first()
        )
        if row:
            return row
    raise PermissionDenied


def open_admin(request, row, now, checked):
    from .two_factor import notify

    request.session.cycle_key()
    row.admin_started_at = now
    row.admin_last_seen_at = now
    row.confirmed_at = checked
    row.expires_at = request.session.get_expiry_date()
    row.save(
        update_fields=[
            "admin_started_at",
            "admin_last_seen_at",
            "confirmed_at",
            "expires_at",
        ]
    )
    notify(request.user, "admin_open")


@transaction.atomic
def authorize(request):
    row = locked(request)
    now = timezone.now()
    interactive = (
        request.headers.get("Sec-Fetch-Dest", "document") == "document"
        and request.headers.get("X-Requested-With") != "XMLHttpRequest"
        and request.resolver_match.url_name not in ("autocomplete", "jsi18n")
    )
    if deadline(row) <= now:
        if row.admin_last_seen_at:
            from .security_events import record
            row.admin_last_seen_at = None
            row.confirmed_at = None
            row.save(update_fields=["admin_last_seen_at", "confirmed_at"])
            record("admin_expired", request.user)
        if (
            row.admin_started_at
            or not fresh(row.verified_at, now)
            or request.method != "GET"
            or not interactive
        ):
            return False
        open_admin(request, row, now, row.verified_at)
    elif (
        now - row.admin_last_seen_at >= MINUTE
        and request.method in ("GET", "POST")
        and interactive
    ):
        row.admin_last_seen_at = now
        row.save(update_fields=["admin_last_seen_at"])
    request.staff_session = row
    request.admin_seconds = int((deadline(row) - now).total_seconds())
    return True
