from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

import pyotp
from cryptography.fernet import Fernet
from django.contrib.auth.models import User
from django.db import connection, connections
from django.test import TransactionTestCase, override_settings

from cartoons import two_factor
from cartoons.models import SecondFactor


@override_settings(
    TOTP_KEY=Fernet.generate_key().decode(),
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
)
class ConcurrentFactorTests(TransactionTestCase):
    def setUp(self):
        self.assertEqual(connection.vendor, "mysql")
        self.assertFalse(connection.mysql_is_mariadb)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT ENGINE FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s",
                [SecondFactor._meta.db_table],
            )
            self.assertEqual(cursor.fetchone(), ("InnoDB",))
        self.user = User.objects.create_user("owner")
        self.secret = "JBSWY3DPEHPK3PXP"
        self.factor = SecondFactor.objects.create(
            user=self.user, last_step=0, revision="test",
            secret=two_factor.cipher().encrypt(self.secret.encode()).decode(),
            recovery=[two_factor.digest("backup-test")],
        )

    def race(self, code):
        ready = Barrier(2, timeout=10)

        def attempt():
            try:
                user = User.objects.get(pk=self.user.pk)
                ready.wait()
                return two_factor.consume(user, code, "test") is not None
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(attempt) for _ in range(2)]
            self.assertCountEqual(
                [job.result(timeout=30) for job in jobs], [True, False]
            )
        self.factor.refresh_from_db()

    def test_backup(self):
        self.race("backup-test")
        self.assertEqual(self.factor.recovery, [])

    def test_totp(self):
        with patch("cartoons.two_factor.time") as clock:
            clock.time.return_value = 30000
            self.race(pyotp.TOTP(self.secret).generate_otp(1000))
        self.assertEqual(self.factor.last_step, 1000)
