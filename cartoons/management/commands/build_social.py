from django.core.management.base import BaseCommand, CommandError

from cartoons.models import Cartoon
from cartoons.social import build_previews


class Command(BaseCommand):
    help = "Подготовить недостающие обложки и GIF для мультов"

    def handle(self, **options):
        failed = 0
        items = Cartoon.objects.exclude(preview="").only(
            "pk", "preview", "created_at",
        )
        for item in items.iterator():
            try:
                build_previews(item)
            except (OSError, ValueError) as error:
                self.stderr.write(f"{item.pk} - {error}")
                failed += 1
        if failed:
            raise CommandError(f"Ошибок - {failed}")
