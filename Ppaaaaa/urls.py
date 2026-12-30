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
from cartoons import two_factor
from cartoons import views as cartoon_views

urlpatterns = [
    path("admin/login/", two_factor.PasswordLogin.as_view(
        authentication_form=AdminAuthenticationForm,
        next_page="admin:index",
    )),
    path("accounts/login/", two_factor.PasswordLogin.as_view()),
    path("accounts/verify/", two_factor.second_step, name="second_step"),
    path("settings/security/", two_factor.security, name="security"),
    path('admin/', admin.site.urls),
    path("leaves/", include("cartoons.leaves")),
    path("", include("wiki.urls")),
    # сброс пароля - своя версия с ограничением частоты (до стандартных)
    path('accounts/password_reset/',
         cartoon_views.RateLimitedPasswordResetView.as_view(),
         name='password_reset'),
    path('accounts/', include('django.contrib.auth.urls')),
    path('', include('cartoons.urls')),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL,
                          document_root=settings.MEDIA_ROOT)
