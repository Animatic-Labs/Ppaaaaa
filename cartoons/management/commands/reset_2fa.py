from django.conf import settings
from django.contrib.auth import SESSION_KEY
from django.contrib.sessions.models import Session
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from cartoons.models import SecondFactor, StaffSession
from cartoons.two_factor import logger, notify


def revoke_sessions(user):
    if settings.SESSION_ENGINE != "django.contrib.sessions.backends.db":
        raise CommandError("Сброс требует сеансов Django в БД")
    active = Session.objects.filter(expire_date__gt=timezone.now())
    keys = []
    for session in active.iterator(chunk_size=200):
        if session.get_decoded().get(SESSION_KEY) == str(user.pk):
            keys.append(session.pk)
    for start in range(0, len(keys), 200):
        Session.objects.filter(pk__in=keys[start:start + 200]).delete()


class Command(BaseCommand):
    help = "Сброс 2FA после ручной проверки владельца аккаунта"

    def add_arguments(self, parser):
        parser.add_argument("user_id", type=int)
        parser.add_argument("--username", required=True)

    @transaction.atomic
    def handle(self, user_id, username, **options):
        factor = (
            SecondFactor.objects.select_for_update()
            .filter(user_id=user_id)
            .first()
        )
        if not factor or factor.user.username != username:
            raise CommandError("Проверьте ID, C-key и состояние 2FA")
        user = factor.user
        revoke_sessions(user)
        StaffSession.objects.filter(user=user, revoked_at=None).update(
            revoked_at=timezone.now()
        )
        factor.delete()
        notify(user, "Администратор отключил двухфакторную аутентификацию")
        logger.warning("Admin reset 2FA, user=%s", user_id)
        self.stdout.write("2FA отключена")
