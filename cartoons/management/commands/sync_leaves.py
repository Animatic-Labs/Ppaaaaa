import requests
from django.core.management.base import BaseCommand, CommandError

from cartoons import leaves
from cartoons.models import FanLink, LeafOrder


class Command(BaseCommand):
    help = "Проверка платежей и ролей подписчиков"

    def handle(self, **options):
        jobs = []
        if leaves.payments():
            jobs.append((LeafOrder.objects.filter(state="pending"),
                         leaves.check_order))
        if leaves.discord_ready():
            jobs.append((FanLink.objects.filter(owner__isnull=False),
                         leaves.check_fan))
        errors = 0
        for items, check in jobs:
            for item in items.iterator():
                try:
                    check(item)
                except (requests.RequestException, ValueError, KeyError):
                    errors += 1
                    self.stderr.write(f"{check.__name__} {item.pk}")
        if errors:
            raise CommandError(f"Ошибок синхронизации: {errors}")
