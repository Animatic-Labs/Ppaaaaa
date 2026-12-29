from django.db import transaction
from django.db.models.signals import post_delete, pre_delete
from django.dispatch import receiver
from axes.signals import user_locked_out
from django.core.mail import send_mail
from django.conf import settings
from django.urls import reverse
from django.utils import timezone


@receiver(user_locked_out)
def notify_lockout(sender, request, username, ip_address, **kwargs):
    """Письмо о блокировке без логина и IP. Детали остаются в axes."""
    now = timezone.now().strftime('%d.%m.%Y %H:%M UTC')
    log_url = (settings.SITE_URL
               + reverse('admin:axes_accessattempt_changelist'))
    subject = 'Блокировка входа на сайте'
    message = (f'Сработала блокировка после множества неудачных попыток '
               f'входа.\nВремя: {now}\nКого и откуда заблокировали - '
               f'в журнале попыток входа: {log_url}')

    send_mail(subject, message, settings.DEFAULT_FROM_EMAIL, [
        settings.ADMIN_EMAIL], fail_silently=True)


@receiver(post_delete, sender="cartoons.Cartoon")
def delete_social_previews(sender, instance, **kwargs):
    from .social import paths

    if instance.preview:
        storage = instance.preview.storage
        for path in paths(instance):
            transaction.on_commit(
                lambda name=path: storage.delete(name), robust=True,
            )


@receiver(pre_delete, sender="cartoons.Cartoon")
def refund_sound(sender, instance, **kwargs):
    from .leaves import settle_sound
    item = sender.objects.select_for_update().filter(
        pk=instance.pk, sound_paid=True).first()
    if item:
        settle_sound(item, None)
