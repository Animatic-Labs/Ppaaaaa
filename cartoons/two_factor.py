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
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods

from . import ratelimit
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
        if request.user.is_authenticated:
            factor = factor_for(request.user)
            request.has_factor = bool(factor)
            expected = factor.pk if factor else None
            if request.session.get("verified") != expected:
                logout(request)
        return get_response(request)

    return middleware


def trusted(user, factor):
    return digest(
        f"{user.pk}:{user.get_session_auth_hash()}:" f"{factor.revision}"
    )


class PasswordLogin(LoginView):
    def form_valid(self, form):
        user = form.get_user()
        factor = factor_for(user)
        if not factor:
            return super().form_valid(form)
        token = self.request.get_signed_cookie(
            "trusted", default="", max_age=30 * DAY
        )
        if constant_time_compare(token, trusted(user, factor)):
            response = super().form_valid(form)
            self.request.session["verified"] = factor.pk
            return response
        self.request.session.cycle_key()
        self.request.session["challenge"] = signing.dumps(
            [
                user.pk,
                user.get_session_auth_hash(),
                factor.revision,
                self.get_success_url(),
                user.backend,
            ],
            salt="challenge",
        )
        return redirect("second_step")


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def second_step(request):
    try:
        pk, check, revision, target, backend = signing.loads(
            request.session.get("challenge", ""), salt="challenge", max_age=300
        )
        user = User.objects.get(pk=pk, is_active=True)
    except (signing.BadSignature, User.DoesNotExist):
        return redirect("login")
    if not constant_time_compare(check, user.get_session_auth_hash()):
        return redirect("login")
    if request.method == "POST":
        factor = consume(user, request.POST.get("code", ""), revision)
        if factor:
            request.session.pop("challenge", None)
            login(request, user, backend=backend)
            request.session["verified"] = factor.pk
            safe = url_has_allowed_host_and_scheme(
                target, {request.get_host()}, request.is_secure()
            )
            response = redirect(target if safe else "index")
            if request.POST.get("trust"):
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
    return render(request, PAGE, {"challenge": True})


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


def issue(request, factor):
    codes = [secrets.token_hex(8) for _ in range(10)]
    factor.recovery = [digest(code) for code in codes]
    factor.revision = secrets.token_hex(16)
    factor.save()
    request.session["verified"] = factor.pk
    request.session.cycle_key()
    return render(request, PAGE, {"codes": codes})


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
                return issue(request, factor)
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
        {"factor": factor, "configured": bool(settings.TOTP_KEY)},
    )
