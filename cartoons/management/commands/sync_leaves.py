from django.core.management.base import BaseCommand, CommandError

from cartoons import leaves
from cartoons.models import FanLink, LeafOrder


class Command(BaseCommand):
    help = "Проверка платежей и ролей подписчиков"

    def add_arguments(self, parser):
        parser.add_argument("--payments-only", action="store_true")

    def handle(self, **options):
        jobs = []
        if leaves.yoo_ready():
            orders = LeafOrder.objects.filter(state="pending").exclude(
                payment__startswith="rk:")
            jobs.append((orders, leaves.check_order))
        elif options["payments_only"]:
            raise CommandError("ЮKassa не настроена")
        if not options["payments_only"] and leaves.discord_ready():
            jobs.append((FanLink.objects.filter(owner__isnull=False),
                         leaves.check_fan))
        errors = 0
        for items, check in jobs:
            for item in items.iterator():
                try:
                    check(item)
                except leaves.API_ERRORS:
                    errors += 1
                    self.stderr.write(f"{check.__name__} {item.pk}")
        if errors:
            raise CommandError(f"Ошибок синхронизации: {errors}")
