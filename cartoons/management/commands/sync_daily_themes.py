from django.core.management.base import BaseCommand

from cartoons.daily_themes import advance


class Command(BaseCommand):
    help = "Выбрать тему дня и распределить завершённые призовые фонды"

    def handle(self, *args, **options):
        advance()
        self.stdout.write("Темы дня обновлены")
