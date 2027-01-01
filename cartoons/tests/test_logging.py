from django.core import mail
from django.test import TestCase, override_settings

from axes.signals import user_locked_out


@override_settings(ADMIN_EMAIL='admin@x.ru',
                   SITE_URL='https://ppaaaaa.ru')
class LockoutNotificationTests(TestCase):
    def test_lockout_alert_has_no_login_or_ip(self):
        with self.captureOnCommitCallbacks(execute=True):
            user_locked_out.send(
                sender="test", request=None, username="secret_login",
                ip_address="203.0.113.7",
            )
            self.assertEqual(len(mail.outbox), 0)
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotIn("/admin/", mail.outbox[0].body)
        letter = mail.outbox[0].subject + mail.outbox[0].body
        self.assertNotIn('secret_login', letter)
        self.assertNotIn('203.0.113.7', letter)
