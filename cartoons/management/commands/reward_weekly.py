from django.core.management.base import BaseCommand

from cartoons.weekly import settle


class Command(BaseCommand):
    help = "Начислить листики за сутки в десятке недельных трендов"

    def handle(self, **options):
        settle()
