"""
Конфигурация URL для проекта Ppaaaaa.

Список `urlpatterns` направляет URL-адреса на view. Подробнее см.:
    https://docs.djangoproject.com/en/4.2/topics/http/urls/
Примеры:
Функциональные view
    1. Добавьте импорт: from my_app import views
    2. Добавьте URL в urlpatterns: path('', views.home, name='home')
View на основе классов
    1. Добавьте импорт: from other_app.views import Home
    2. Добавьте URL в urlpatterns: path('', Home.as_view(), name='home')
Подключение другого URLconf
    1. Импортируйте функцию include(): from django.urls import include, path
    2. Добавьте URL в urlpatterns: path('blog/', include('blog.urls'))
"""
from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static

from django.contrib.admin.forms import AdminAuthenticationForm
from cartoons import security_email, session_views, two_factor
from django.contrib.auth.views import PasswordResetConfirmView
from django.db import transaction
from cartoons import views as cartoon_views

from .admin_security import available_path

public_patterns = [
    path("accounts/login/", two_factor.PasswordLogin.as_view()),
    path("accounts/verify/", two_factor.second_step, name="second_step"),
    path("settings/security/", two_factor.security, name="security"),
    path("leaves/", include("cartoons.leaves")),
    path("", include("wiki.urls")),
    # сброс пароля - своя версия с ограничением частоты (до стандартных)
    path('accounts/password_reset/',
         cartoon_views.RateLimitedPasswordResetView.as_view(),
         name='password_reset'),
    path("accounts/reset/<uidb64>/<token>/",
         transaction.atomic(PasswordResetConfirmView.as_view()),
         name="password_reset_confirm"),
    path('accounts/', include('django.contrib.auth.urls')),
    path('', include('cartoons.urls')),
]


def admin_patterns():
    prefix = available_path(public_patterns)
    if not prefix:
        return []
    return [
        path(f"{prefix}/session/email/", security_email.confirm,
             name="verify_staff_email"),
        path(f"{prefix}/session/confirm/", session_views.confirm,
             name="confirm_admin"),
        path(f"{prefix}/session/close/", session_views.close_admin,
             name="close_admin"),
        path(f"{prefix}/session/extend/", session_views.extend_admin,
             name="extend_admin"),
        path(f"{prefix}/session/status/", session_views.status,
             name="admin_status"),
        path(f"{prefix}/login/", two_factor.PasswordLogin.as_view(
            authentication_form=AdminAuthenticationForm,
            next_page="admin:index",
        )),
        path(
            f"{prefix}/default-avatar/<int:pk>/crop/",
            cartoon_views.admin_default_avatar_crop,
            name="admin_default_avatar_crop",
        ),
        path(
            f"{prefix}/default-avatar/<int:pk>/save/",
            cartoon_views.set_default_avatar,
            name="set_default_avatar",
        ),
        path(f"{prefix}/", admin.site.urls),
    ]


urlpatterns = admin_patterns() + public_patterns

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL,
                          document_root=settings.MEDIA_ROOT)
