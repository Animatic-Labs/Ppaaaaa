from django.db import transaction
from django.db.models.signals import (
    post_delete, post_save, pre_delete, pre_save,
)
from django.dispatch import receiver
from axes.signals import user_locked_out
from django.contrib.auth.models import User
from django.contrib.auth.signals import user_logged_in, user_logged_out

from .security_events import current, notify, record
from .security_notices import alert


@receiver(user_locked_out)
def notify_lockout(sender, request, username, ip_address, **kwargs):
    user = User.objects.filter(
        username=username, is_active=True, is_superuser=True
    ).first()
    alert("locked", user, request)


@receiver(user_logged_in)
def login_event(sender, user, request, **kwargs):
    record("login", user, request=request)


@receiver(user_logged_out)
def logout_event(sender, user, request, **kwargs):
    if user:
        record("logout", user, request=request)


@receiver(pre_save, sender=User)
def before_account(sender, instance, raw, update_fields, **kwargs):
    instance._security_previous = None
    if raw or not instance.pk or update_fields == {"last_login"}:
        return
    if current() is not None:
        instance._security_previous = User.objects.filter(
            pk=instance.pk
        ).values("password", "email", "is_staff", "is_superuser",
                 "is_active").first()


@receiver(post_save, sender=User)
def account_saved(sender, instance, created, raw, update_fields, **kwargs):
    if raw:
        return
    if created and instance.is_superuser:
        notify(instance, "owner_created")
        return
    old = getattr(instance, "_security_previous", None)
    instance._security_previous = None
    if not old:
        return
    changed = {
        key: getattr(instance, key) for key in old
        if (not update_fields or key in update_fields)
        and getattr(instance, key) != old[key]
    }
    if "password" in changed:
        notify(instance, "password", changes={"password": True})
    if "email" in changed and (old["is_staff"] or old["is_superuser"]):
        notify(instance, "email", previous=old["email"],
               changes={"email": True})
    rights = {
        k: v for k, v in changed.items()
        if k in {"is_staff", "is_superuser", "is_active"}
    }
    if rights and (old["is_staff"] or instance.is_staff
                   or old["is_superuser"] or instance.is_superuser):
        notify(instance, "roles", changes=rights)


@receiver(pre_delete, sender="cartoons.Cartoon")
@receiver(pre_delete, sender="cartoons.Comment")
def deletion_event(sender, instance, origin, **kwargs):
    if current() and getattr(origin, "model", type(origin)) is sender:
        kind = sender._meta.model_name
        record(kind + "_deleted", target=kind, pk=instance.pk)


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


@receiver(post_save, sender="cartoons.Cartoon")
@transaction.atomic
def new_cartoon(sender, instance, created, raw, **kwargs):
    from .models import Mute, Studio, Subscription
    from .notifications import notify as send_notice, studio_notice

    if instance.is_draft or instance.studio_id:
        return
    if raw or not created or not instance.author_id or not instance.in_album:
        return
    if Mute.active().filter(user_id=instance.author_id).exists():
        return
    studios = Studio.objects.filter(
        subscriptions=instance.author, closing=None, muted=False,
    )
    for pk in studios.values_list("pk", flat=True):
        studio_notice(pk, "publish", instance.author, cartoon=instance)
    followers = Subscription.objects.filter(
        author_id=instance.author_id, follower__is_active=True,
    ).order_by("follower_id").values_list("follower_id", flat=True)
    for pk in followers.iterator():
        send_notice(pk, "publish", instance.author, cartoon=instance)


@receiver(post_save, sender="cartoons.UserBlock")
def remove_subscriptions(sender, instance, raw, **kwargs):
    from .subscriptions import disconnect

    if not raw:
        disconnect(instance.blocker_id, instance.blocked_id)
