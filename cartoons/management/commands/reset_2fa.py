from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from cartoons.models import SecondFactor
from cartoons.two_factor import logger, notify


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
        factor.delete()
        notify(user, "Администратор отключил двухфакторную аутентификацию")
        logger.warning("Admin reset 2FA, user=%s", user_id)
        self.stdout.write("2FA отключена")
