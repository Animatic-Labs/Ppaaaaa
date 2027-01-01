from django.core.management.base import BaseCommand

from cartoons.frame_uploads import cutoff
from cartoons.models import FrameUpload


class Command(BaseCommand):
    help = "Удалить незавершённые загрузки PNG старше часа."

    def handle(self, *args, **options):
        expired = FrameUpload.objects.filter(created_at__lt=cutoff())
        files = expired.count()
        expired.delete()
        self.stdout.write(
            "Удалено загрузок: %d. Временные PNG удалены каскадом." % files)
