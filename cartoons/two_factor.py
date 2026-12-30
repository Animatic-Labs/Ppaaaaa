import base64
import logging
import secrets
import time
from datetime import timedelta
from io import BytesIO

import pyotp
import qrcode
from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.auth.views import LoginView
from django.core import signing
from django.core.mail import send_mail
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from . import admin_access, login_limits, ratelimit, staff_sessions
from .models import SecondFactor

DAY = 86400
ERROR = (
    "Код неверный или уже использован. Дождитесь нового кода. "
    "После пяти ошибок подождите пять минут."
)
PAGE = "cartoons/security.html"
logger = logging.getLogger(__name__)


def cipher():
    return Fernet(settings.TOTP_KEY)


def digest(value):
    return salted_hmac("recovery", value, algorithm="sha256").hexdigest()


def notify(user, event):
    if user.email:

        def deliver():
            try:
                send_mail(
                    "Ппааааа - безопасность",
                    event + ". Если это "
                    "были не вы, обратитесь к администратору.",
                    settings.DEFAULT_FROM_EMAIL,
                    [user.email],
                )
            except Exception:
                logger.error("Security email failed, user=%s", user.pk)

        transaction.on_commit(deliver)


def factor_for(user):
    return SecondFactor.objects.filter(user=user).first()


def step(secret, code, last=-1):
    now = int(time.time()) // 30
    otp = pyotp.TOTP(secret)
    for counter in (now, now - 1, now + 1):
        if counter > last and constant_time_compare(
            otp.generate_otp(counter), code
        ):
            return counter
    return None


@transaction.atomic
def consume(user, code, revision, password=None):
    factor = (
        SecondFactor.objects.select_for_update()
        .filter(user=user, revision=revision)
        .first()
    )
    now = timezone.now()
    if not factor or (factor.retry_at and now < factor.retry_at):
        return None
    if factor.retry_at:
        factor.failures = 0
        factor.retry_at = None
    valid = False
    if password is None or user.check_password(password):
        code = code.strip()
        hashed = digest(code)
        if hashed in factor.recovery:
            factor.recovery.remove(hashed)
            valid = True
        elif len(code) == 6 and code.isascii() and code.isdigit():
            try:
                secret = cipher().decrypt(factor.secret.encode()).decode()
            except (InvalidToken, ValueError, TypeError):
                logger.error("TOTP key unavailable, user=%s", user.pk)
                return None
            counter = step(secret, code, factor.last_step)
            if counter is not None:
                factor.last_step = counter
                valid = True
    if valid:
        factor.failures = 0
    else:
        factor.failures += 1
        if factor.failures >= 5:
            factor.retry_at = now + timedelta(minutes=5)
    factor.save()
    return factor if valid else None


def session_guard(get_response):
    def middleware(request):
        if (
            settings.STAFF_2FA_REQUIRED
            and not request.user.is_authenticated
            and request.session.get("staff_proof")
        ):
            request.session.flush()
        if request.user.is_authenticated:
            factor = factor_for(request.user)
            request.has_factor = bool(factor)
            expected = factor.pk if factor else None
            if (
                request.session.get("verified") != expected
                or not admin_access.valid(request, factor)
            ):
                logout(request)
        return get_response(request)

    return middleware


def trusted(user, factor):
    return digest(
        f"{user.pk}:{user.get_session_auth_hash()}:" f"{factor.revision}"
    )


class PasswordLogin(LoginView):
    def get_redirect_url(self):
        if self.authentication_form:
            target = self.request.session.get("admin_return", "")
            if target.startswith(reverse("admin:index")):
                return target
            return ""
        return super().get_redirect_url()

    def get_form_class(self):
        if settings.STAFF_2FA_REQUIRED and self.authentication_form:
            return admin_access.OwnerLoginForm
        return super().get_form_class()

    def post(self, request, *args, **kwargs):
        if login_limits.blocked(request):
            return JsonResponse({"error": "Подождите 10 минут"}, status=429)
        request.count_password = True
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        user = form.get_user()
        factor = factor_for(user)
        mandatory = admin_access.required(user)
        target = self.get_success_url()
        self.request.session.pop("admin_return", None)
        self.request.session.pop("challenge", None)
        if not factor and not mandatory:
            login(self.request, user)
            return redirect(target)
        token = self.request.get_signed_cookie(
            "trusted", default="", max_age=30 * DAY
        )
        if not mandatory and constant_time_compare(
            token, trusted(user, factor)
        ):
            login(self.request, user)
            response = redirect(target)
            self.request.session["verified"] = factor.pk
            return response
        if self.request.user.is_authenticated:
            logout(self.request)
        self.request.session.cycle_key()
        self.request.session.pop("enrollment", None)
        self.request.session["challenge"] = signing.dumps(
            [
                user.pk,
                user.get_session_auth_hash(),
                factor.revision if factor else None,
                target,
                user.backend,
                admin_access.role(user),
                bool(self.authentication_form),
                admin_access.generation() if admin_access.privileged(user)
                else None,
            ],
            salt="challenge",
        )
        response = redirect("second_step")
        if mandatory:
            response.delete_cookie("trusted")
        return response


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def second_step(request):
    try:
        data = signing.loads(
            request.session.get("challenge", ""), salt="challenge", max_age=300
        )
        pk, check, revision, target, backend, role, admin, version = data
        user = User.objects.get(pk=pk, is_active=True)
    except (signing.BadSignature, User.DoesNotExist, ValueError):
        return redirect("login")
    mandatory = admin_access.required(user)
    if (
        not constant_time_compare(check, user.get_session_auth_hash())
        or role != admin_access.role(user)
        or (version and version != admin_access.generation())
        or (admin and mandatory and not admin_access.owner(user))
    ):
        return redirect("login")
    if revision is None:
        if not mandatory or factor_for(user):
            return redirect("login")
        return enroll(request, user, backend)
    if request.method == "POST":
        code = request.POST.get("code", "")
        factor = consume(user, code, revision)
        if factor:
            request.session.pop("challenge", None)
            login(request, user, backend=backend)
            admin_access.mark(
                request, user, factor, staff_sessions.method(code)
            )
            safe = url_has_allowed_host_and_scheme(
                target, {request.get_host()}, request.is_secure()
            )
            response = redirect(target if safe else "index")
            if not mandatory and request.POST.get("trust"):
                response.set_signed_cookie(
                    "trusted",
                    trusted(user, factor),
                    max_age=30 * DAY,
                    httponly=True,
                    secure=not settings.DEBUG or request.is_secure(),
                    samesite="Lax",
                )
            return response
        messages.error(request, ERROR)
    return render(request, PAGE, {"challenge": True, "mandatory": mandatory})


def action_allowed(request):
    factor = factor_for(request.user)
    if not factor:
        return True
    code = request.POST.get("code", "")
    return bool(consume(request.user, code, factor.revision))


def denied():
    return JsonResponse({"error": ERROR, "otp": True}, status=403)


def setup_page(request, secret):
    uri = pyotp.TOTP(secret).provisioning_uri(
        name="Account-" + secrets.token_hex(3), issuer_name="Ppaaaaa"
    )
    png = BytesIO()
    qrcode.make(uri).save(png, format="PNG")
    return render(
        request,
        PAGE,
        {
            "qr": base64.b64encode(png.getvalue()).decode(),
            "manual": secret,
        },
    )


def issue(request, factor, how="totp"):
    codes = [secrets.token_hex(8) for _ in range(10)]
    factor.recovery = [digest(code) for code in codes]
    factor.revision = secrets.token_hex(16)
    factor.save()
    admin_access.mark(request, factor.user, factor, how)
    request.session.cycle_key()
    return render(request, PAGE, {"codes": codes})


@transaction.atomic
def enroll(request, user, backend=None, replacing=None):
    """Provision only after password challenge or verified replacement."""
    bound = digest(str([
        user.pk, user.get_session_auth_hash(),
        replacing.revision if replacing else request.session.get("challenge"),
    ]))
    token = request.session.get("enrollment")
    try:
        key = cipher()
    except (ValueError, TypeError):
        return render(request, PAGE, {"configured": False}, status=503)
    if not token:
        if ratelimit.hit(request, "otp_setup", enrollment_user=user):
            return redirect("login" if backend else "security")
        secret = pyotp.random_base32()
        token = key.encrypt(f"{bound}:{secret}".encode()).decode()
        request.session["enrollment"] = token
        return setup_page(request, secret)
    try:
        check, secret = key.decrypt(
            token.encode(), ttl=300
        ).decode().split(":")
    except (InvalidToken, ValueError):
        request.session.pop("enrollment", None)
        return redirect("login" if backend else "security")
    if not constant_time_compare(check, bound):
        return redirect("login" if backend else "security")
    if request.method != "POST" or request.POST.get("action") != "confirm":
        return setup_page(request, secret)
    if ratelimit.hit(request, "otp_confirm", enrollment_user=user):
        messages.error(request, "Подождите пять минут")
        return redirect("login" if backend else "security")
    counter = step(secret, request.POST.get("code", "").strip())
    if counter is None:
        messages.error(request, ERROR)
        return setup_page(request, secret)
    current = User.objects.select_for_update().get(pk=user.pk)
    if (
        not current.is_active or current.password != user.password
        or admin_access.role(current) != admin_access.role(user)
    ):
        return redirect("login")
    old = SecondFactor.objects.select_for_update().filter(user=user).first()
    if replacing:
        if not old or old.revision != replacing.revision:
            return redirect("security")
        old.delete()
    elif old:
        return redirect("login")
    factor = SecondFactor(
        user=current, last_step=counter,
        secret=key.encrypt(secret.encode()).decode(),
    )
    request.session.pop("enrollment", None)
    request.session.pop("challenge", None)
    if backend:
        login(request, current, backend=backend)
    notify(current, "Подключено новое приложение двухфакторной защиты")
    return issue(request, factor)


@never_cache
@sensitive_post_parameters()
@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def security(request):
    user = request.user
    factor = factor_for(user)
    if request.method == "POST":
        action = request.POST.get("action")
        password = request.POST.get("password", "")
        code = request.POST.get("code", "").strip()
        if factor:
            if admin_access.required(user):
                if action == "disable":
                    return denied()
                if action == "replace":
                    if not consume(user, code, factor.revision, password):
                        return denied()
                    request.session.pop("enrollment", None)
                    return enroll(request, user, replacing=factor)
                if action == "confirm" and request.session.get("enrollment"):
                    return enroll(request, user, replacing=factor)
            if action in ("disable", "renew") and consume(
                user, code, factor.revision, password
            ):
                if action == "disable":
                    factor.delete()
                    request.session.pop("verified", None)
                    notify(user, "Двухфакторная аутентификация отключена")
                    messages.success(request, "Защита отключена")
                    return redirect("security")
                notify(user, "Резервные коды перевыпущены")
                return issue(request, factor, staff_sessions.method(code))
            messages.error(request, "Проверьте пароль. " + ERROR)
        elif action == "start":
            if not settings.TOTP_KEY or ratelimit.hit(request, "otp_setup"):
                messages.error(request, "Настройка временно недоступна")
                return redirect("security")
            if user.check_password(password):
                secret = pyotp.random_base32()
                request.session["setup"] = (
                    cipher()
                    .encrypt(
                        (user.get_session_auth_hash() + ":" + secret).encode()
                    )
                    .decode()
                )
                return setup_page(request, secret)
            messages.error(request, "Проверьте пароль")
        elif action == "confirm":
            token = request.session.pop("setup", "")
            try:
                check, secret = (
                    cipher()
                    .decrypt(token.encode(), ttl=300)
                    .decode()
                    .split(":")
                )
            except InvalidToken:
                return redirect("security")
            if not constant_time_compare(check, user.get_session_auth_hash()):
                return redirect("security")
            if ratelimit.hit(request, "otp_confirm"):
                messages.error(request, "Подождите пять минут")
                return redirect("security")
            counter = step(secret, code)
            if counter is None:
                request.session["setup"] = token
                messages.error(request, "Проверьте код и время на телефоне")
                return setup_page(request, secret)
            User.objects.select_for_update().get(pk=user.pk)
            if factor_for(user):
                return redirect("security")
            factor = SecondFactor(
                user=user,
                last_step=counter,
                secret=cipher().encrypt(secret.encode()).decode(),
            )
            notify(user, "Двухфакторная аутентификация включена")
            return issue(request, factor)
    return render(
        request,
        PAGE,
        {
            "factor": factor, "configured": bool(settings.TOTP_KEY),
            "mandatory": admin_access.required(user),
            "devices": staff_sessions.devices(request),
        },
    )
