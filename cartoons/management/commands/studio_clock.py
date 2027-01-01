from django.core.management.base import BaseCommand
from django.db import transaction

from cartoons.models import Studio
from cartoons.studios import tick


class Command(BaseCommand):
    help = "Завершить голосования и сменить директоров по сроку"

    def handle(self, *args, **options):
        studios = Studio.objects.filter(muted=False, closing=None)
        for pk in studios.values_list("pk", flat=True).iterator():
            with transaction.atomic():
                studio = studios.select_for_update().filter(pk=pk).first()
                if studio:
                    tick(studio)
