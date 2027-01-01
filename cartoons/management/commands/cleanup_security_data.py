from django.core.management.base import BaseCommand, CommandError

from cartoons.security_cleanup import cleanup


class Command(BaseCommand):
    help = "Очистить устаревшие данные безопасности"

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=200)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, limit, **options):
        if not 1 <= limit <= 500:
            raise CommandError("Допустимый размер пачки - от 1 до 500")
        result = cleanup(limit, dry_run=options["dry_run"])
        self.stdout.write(str(result))
