"""Подтверждение действий и завершение сеансов персонала."""

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from . import admin_access, staff_sessions as sessions, two_factor
from .models import StaffSession
from .security_events import record


def challenge(request):
    request.session["admin_return"] = request.path
    return redirect("confirm_admin")


def verify(request, row):
    code = request.POST.get("code", "")
    if not two_factor.consume(request.user, code, row.factor_revision):
        return False
    row.method = sessions.method(code)
    row.verified_at = timezone.now()
    row.save(update_fields=["method", "verified_at"])
    return True


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
@transaction.atomic
def confirm(request):
    if not request.user.is_authenticated:
        return redirect("admin:login")
    if not admin_access.owner(request.user):
        raise PermissionDenied
    row = sessions.locked(request, checking_code=request.method == "POST")
    error = ""
    if request.method == "POST":
        if verify(request, row):
            now = timezone.now()
            if sessions.deadline(row) <= now:
                sessions.open_admin(request, row, now, row.verified_at)
            else:
                row.confirmed_at = row.verified_at
                row.save(update_fields=["confirmed_at"])
            target = request.session.pop("admin_return", "")
            root = reverse("admin:index")
            return redirect(target if target.startswith(root) else root)
        error = two_factor.ERROR
    return render(request, "cartoons/confirm_admin.html", {"error": error})


@require_POST
@transaction.atomic
def close_admin(request):
    row = sessions.locked(request)
    if row.admin_last_seen_at:
        record("admin_close", request.user)
    row.admin_last_seen_at = None
    row.confirmed_at = None
    row.admin_started_at = row.admin_started_at or timezone.now()
    row.save(
        update_fields=[
            "admin_last_seen_at",
            "confirmed_at",
            "admin_started_at",
        ]
    )
    request.session.pop("admin_return", None)
    return redirect("security")


@require_POST
@transaction.atomic
def extend_admin(request):
    row = sessions.locked(request)
    now = timezone.now()
    if sessions.deadline(row) <= now:
        return JsonResponse({"expired": True}, status=403)
    if now - row.admin_last_seen_at >= sessions.MINUTE:
        row.admin_last_seen_at = now
        row.save(update_fields=["admin_last_seen_at"])
    return remaining(row, now)


def remaining(row, now):
    seconds = (sessions.deadline(row) - now).total_seconds()
    fixed = row.admin_started_at and row.admin_started_at + sessions.MAXIMUM
    return JsonResponse(
        {
            "seconds": max(0, int(seconds)),
            "extendable": bool(seconds > 0 and fixed > sessions.deadline(row)),
        }
    )


@require_http_methods(["GET"])
def status(request):
    row = getattr(request, "staff_session", None)
    if not row:
        raise PermissionDenied
    return remaining(row, timezone.now())


@require_POST
@transaction.atomic
def revoke(request, pk):
    current = sessions.locked(request)
    rows = StaffSession.objects.filter(user=request.user, pk=pk)
    if current.pk == pk or not rows.exists():
        raise Http404
    if rows.filter(revoked_at=None).update(revoked_at=timezone.now()):
        record("session_revoked", request.user)
    return redirect("security")


@sensitive_post_parameters()
@require_POST
@transaction.atomic
def revoke_others(request):
    current = sessions.locked(request, checking_code=True)
    if not verify(request, current):
        return two_factor.denied()
    now = timezone.now()
    count = sessions.active(request.user, now).exclude(pk=current.pk).update(
        revoked_at=now
    )
    record("others_revoked", request.user, changes={"count": count})
    return redirect("security")
