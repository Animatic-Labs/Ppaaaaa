from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from wiki.models import Picture


class Command(BaseCommand):
    help = "Проверка неиспользуемых изображений старше 30 дней."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        old = Picture.objects.filter(
            created__lt=timezone.now() - timedelta(days=30),
            revisions__isnull=True,
        )
        self.stdout.write(f"Не привязано к редакциям: {old.count()}")
        if options["apply"]:
            for pk in old.values_list("pk", flat=True).iterator():
                with transaction.atomic():
                    obj = (
                        Picture.objects.select_for_update()
                        .filter(pk=pk)
                        .only("pk")
                        .first()
                    )
                    if obj and not obj.revisions.exists():
                        obj.delete()
