"""Настройки тестового процесса не требуют рабочего адреса админки."""
import secrets

from django.test import override_settings
from django.test.runner import DiscoverRunner


class IsolatedAdminRunner(DiscoverRunner):
    def run_tests(self, *args, **kwargs):
        with override_settings(ADMIN_PATH=secrets.token_hex(16)):
            return super().run_tests(*args, **kwargs)
