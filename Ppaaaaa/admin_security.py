"""Настройки закрытого маршрута и защита ответов с учётными данными."""
import logging
import re
from urllib.parse import urlsplit

from django.conf import settings
from django.core.checks import Error, Tags, register
from django.urls import URLResolver
from django.utils.cache import add_never_cache_headers
from django.utils.crypto import salted_hmac


def configured_path():
    value = settings.ADMIN_PATH
    if settings.DEBUG and value in (None, "admin"):
        return "admin"
    if isinstance(value, str) and re.fullmatch("[a-f0-9]{32}", value):
        return value
    return None


def occupied(patterns, prefix):
    for entry in patterns:
        if str(entry.pattern).split("/", 1)[0] == prefix:
            return True
        match = entry.pattern.match(prefix + "/")
        if match:
            rest = match[0]
            if not rest or not isinstance(entry, URLResolver):
                return True
            if rest == prefix + "/" and occupied(entry.url_patterns, prefix):
                return True
    return False


def available_path(patterns):
    prefix = configured_path()
    if not prefix:
        return None
    for url in (settings.STATIC_URL, settings.MEDIA_URL):
        if url and urlsplit(url).path.strip("/").split("/")[0] == prefix:
            return None
    return None if occupied(patterns, prefix) else prefix


def generation():
    return salted_hmac("admin-route", configured_path() or "").hexdigest()


@register(Tags.security, deploy=True)
def check_admin_settings(app_configs, **kwargs):
    from .urls import public_patterns

    issues = []
    if not available_path(public_patterns):
        issues.append(Error(
            "Админка закрыта. Проверьте ADMIN_PATH и конфликт маршрутов.",
            id="ppaaaaa.E001",
        ))
    if not settings.DEBUG:
        if not settings.ALLOWED_HOSTS or any(
            not host or "*" in host or host.startswith(".")
            for host in settings.ALLOWED_HOSTS
        ):
            issues.append(Error(
                "Укажите явные домены в ALLOWED_HOSTS.", id="ppaaaaa.E002"
            ))
        if not (
            settings.SESSION_COOKIE_SECURE and settings.CSRF_COOKIE_SECURE
            and settings.SESSION_COOKIE_HTTPONLY
            and settings.SESSION_COOKIE_SAMESITE == "Lax"
            and settings.SECURE_CONTENT_TYPE_NOSNIFF
        ):
            issues.append(Error(
                "Проверьте параметры cookies и nosniff.", id="ppaaaaa.E003"
            ))
    return issues


class PrivateFormatter(logging.Formatter):
    def format(self, record):
        text = super().format(record)
        prefix = configured_path()
        if prefix and prefix != "admin":
            return text.replace(prefix, "[private]")
        return text


def private_responses(get_response):
    def middleware(request):
        path = request.path_info
        prefix = configured_path()
        private = prefix and path.split("/", 2)[1:2] == [prefix]
        if private:
            # Axes читает META, маршрутизация использует request.path_info.
            request.META["PATH_INFO"] = "/[private]/"
        response = get_response(request)
        if private or path.startswith(("/accounts/", "/settings/security/")):
            add_never_cache_headers(response)
            response["Referrer-Policy"] = "same-origin"
            response["X-Frame-Options"] = "DENY"
            response["X-Content-Type-Options"] = "nosniff"
            if getattr(settings, "ADMIN_CSP_REPORT_ONLY", False):
                response["Content-Security-Policy-Report-Only"] = (
                    "script-src 'self'; object-src 'none'; "
                    "base-uri 'self'; frame-ancestors 'none'"
                )
        return response

    return middleware
