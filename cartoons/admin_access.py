"""Проверки персонала на сайте и в Django Admin."""
from django.conf import settings
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.models import User
from django.contrib.auth.signals import user_logged_in
from django.core.exceptions import PermissionDenied
from django.dispatch import receiver
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.utils.deprecation import MiddlewareMixin

from Ppaaaaa.admin_security import generation
from . import staff_sessions


def privileged(user):
    return user.is_staff or user.is_superuser


@receiver(user_logged_in, dispatch_uid="cartoons.admin_generation")
def bind_route(sender, request, user, **kwargs):
    if request is not None and privileged(user):
        request.session.pop("admin_notified", None)
        request.session["admin_generation"] = generation()


def required(user):
    return settings.STAFF_2FA_REQUIRED and privileged(user)


def owner(user):
    return user.is_active and user.is_staff and user.is_superuser


def role(user):
    flags = [user.is_staff, user.is_superuser]
    if required(user):
        groups = list(user.groups.order_by("pk").values_list("pk", flat=True))
        rights = (
            [] if user.is_superuser else sorted(user.get_all_permissions())
        )
        state = [user.pk, user.get_session_auth_hash(), groups, rights]
        flags.append(salted_hmac("role", str(state)).hexdigest())
    return flags


def mark(request, user, factor, how="totp"):
    request.session["verified"] = factor.pk
    if required(user):
        request.session["staff_proof"] = [role(user), factor.revision]
        staff_sessions.begin(request, user, factor, how)


def valid(request, factor):
    user = request.user
    stamp = request.session.get("admin_generation")
    if (stamp or privileged(user)) and stamp != generation():
        return False
    proof = request.session.get("staff_proof")
    if settings.STAFF_2FA_REQUIRED and (proof or privileged(user)):
        return bool(
            factor and user.is_active and privileged(user)
            and proof == [role(user), factor.revision]
            and staff_sessions.load(request, factor)
        )
    return True


class OwnerLoginForm(AuthenticationForm):
    def confirm_login_allowed(self, user):
        if not owner(user):
            raise self.get_invalid_login_error()


def ask_login(request):
    if request.method == "GET":
        request.session["admin_return"] = request.path
    return redirect("admin:login")


class ConfirmationRequired(Exception):
    pass


def needs_code(request):
    row = getattr(request, "staff_session", None)
    return row and not staff_sessions.fresh(row.confirmed_at, timezone.now())


def sensitive_post(request, name):
    if request.method != "POST":
        return False
    return (
        "delete_selected" in request.POST.getlist("action")
        or name.startswith("auth_group_")
        or name in (
            "auth_user_delete", "auth_user_password_change", "password_change",
        )
    )


class AdminGate(MiddlewareMixin):
    def process_exception(self, request, exception):
        from .security_email import VerifyAddress, start

        if isinstance(exception, VerifyAddress):
            return start(request)
        if isinstance(exception, ConfirmationRequired):
            from .session_views import challenge

            return challenge(request)

    def process_view(self, request, view, args, kwargs):
        match = request.resolver_match
        if match.url_name in ("close_admin", "extend_admin", "admin_status"):
            if not request.user.is_authenticated or not owner(request.user):
                raise PermissionDenied
            return
        if match.namespace != "admin" and match.url_name not in (
            "admin_default_avatar_crop", "set_default_avatar",
            "verify_staff_email",
        ):
            return
        user = request.user
        if not user.is_authenticated:
            if match.url_name == "set_default_avatar":
                # Сохранить JSON-ответ 403 самого обработчика.
                return
            return ask_login(request)
        if not settings.STAFF_2FA_REQUIRED:
            if match.namespace == "admin" and not user.is_staff:
                raise PermissionDenied
            if (
                owner(user) and request.method == "GET"
                and not request.session.get("admin_notified")
            ):
                from .security_events import notify

                notify(user, "admin_open")
                request.session["admin_notified"] = True
            return
        if not owner(user) or not request.session.get("staff_proof"):
            raise PermissionDenied
        from .session_views import challenge

        if not staff_sessions.authorize(request):
            return challenge(request)
        if match.url_name == "verify_staff_email" and needs_code(request):
            return challenge(request)
        if needs_code(request) and sensitive_post(
            request, match.url_name or ""
        ):
            return challenge(request)


def protect_owners(excluded):
    """Call inside the admin write transaction before changing users."""
    if not settings.STAFF_2FA_REQUIRED:
        return
    owners = set(
        User.objects.select_for_update().filter(
            is_active=True, is_staff=True, is_superuser=True
        ).order_by("pk").values_list("pk", flat=True)
    )
    if owners and not owners.difference(excluded):
        raise PermissionDenied("Нельзя убрать последнего администратора")
