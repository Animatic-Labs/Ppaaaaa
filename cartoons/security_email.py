"""Подтверждение нового адреса персонала перед записью в БД."""

import json
import secrets

from cryptography.fernet import InvalidToken
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseForbidden
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from . import ratelimit
from .admin_access import needs_code, owner
from .security_notices import cipher, send


class VerifyAddress(Exception):
    pass


def guard(request, obj, form):
    if not obj.pk or "email" not in form.changed_data:
        return
    original = User.objects.select_for_update().get(pk=obj.pk)
    if not any(
        (
            original.is_staff,
            original.is_superuser,
            obj.is_staff,
            obj.is_superuser,
        )
    ):
        return
    if not owner(request.user) or not obj.email:
        raise PermissionDenied
    request.new_address = (original, obj.email)
    raise VerifyAddress


def fingerprint(user):
    return salted_hmac(
        "email-change",
        str(
            [
                user.pk,
                user.email,
                user.get_session_auth_hash(),
                user.is_staff,
                user.is_superuser,
            ]
        ),
    ).hexdigest()


def start(request):
    user, email = request.new_address
    if ratelimit.hit(request, "email_start"):
        return HttpResponseForbidden(
            "Слишком много попыток. Попробуйте позже."
        )
    code = f"{secrets.randbelow(10**8):08d}"
    payload = [
        request.user.pk,
        user.pk,
        fingerprint(user),
        email,
        salted_hmac("email-code", code).hexdigest(),
    ]
    request.session.pop("change_address", None)
    try:
        send(
            email,
            "Ппааааа - подтверждение адреса",
            f"Код подтверждения - {code}. Срок действия - 5 минут. "
            "Если вы не запрашивали смену, никому не передавайте код.",
        )
    except Exception:
        return render(
            request,
            "cartoons/verify_address.html",
            {"unavailable": True},
            status=503,
        )
    request.session["change_address"] = (
        cipher().encrypt(json.dumps(payload).encode()).decode()
    )
    return redirect("verify_staff_email")


@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
@transaction.atomic
def confirm(request):
    if not request.user.is_authenticated or not owner(request.user):
        raise PermissionDenied
    try:
        token = request.session.get("change_address", "")
        uid, pk, state, email, expected = json.loads(
            cipher().decrypt(token.encode(), ttl=300)
        )
    except (InvalidToken, ValueError):
        return redirect("admin:index")
    if uid != request.user.pk or needs_code(request):
        raise PermissionDenied
    if request.method == "GET":
        return render(request, "cartoons/verify_address.html")
    if ratelimit.hit(request, "email_confirm"):
        request.session.pop("change_address", None)
        raise PermissionDenied
    value = request.POST.get("code", "").strip()
    if not constant_time_compare(
        salted_hmac("email-code", value).hexdigest(), expected
    ) or not request.user.check_password(request.POST.get("password", "")):
        return render(request, "cartoons/verify_address.html", {"error": True})
    user = User.objects.select_for_update().get(pk=pk)
    if not constant_time_compare(fingerprint(user), state):
        raise PermissionDenied
    if User.objects.exclude(pk=pk).filter(email__iexact=email).exists():
        raise PermissionDenied
    request.session.pop("change_address", None)
    user.email = email
    user.save(update_fields=["email"])
    return redirect(reverse("admin:auth_user_change", args=[pk]))
