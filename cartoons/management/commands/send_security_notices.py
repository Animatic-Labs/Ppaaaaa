from django.core.management.base import BaseCommand, CommandError

from cartoons.security_notices import process


class Command(BaseCommand):
    help = "Обработать очередь писем безопасности"

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=20)

    def handle(self, limit, **options):
        if not 1 <= limit <= 500:
            raise CommandError("Допустимый размер пачки - от 1 до 500")
        result = process(limit)
        self.stdout.write(str(result))
