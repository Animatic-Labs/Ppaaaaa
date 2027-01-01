from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from .models import Mute, Subscription, UserBlock
from .notifications import notify
from . import ratelimit


def lock_pair(user, target):
    list(User.objects.select_for_update().filter(
        pk__in=[user.pk, target.pk],
    ).order_by("pk").values_list("pk", flat=True))


def disconnect(user, target):
    Subscription.objects.filter(
        Q(follower=user, author=target) | Q(follower=target, author=user),
    ).delete()


def blocked_ids(user, ids):
    pairs = UserBlock.objects.filter(
        Q(blocker=user, blocked_id__in=ids)
        | Q(blocked=user, blocker_id__in=ids),
    ).values_list("blocker_id", "blocked_id")
    return {pk for pair in pairs for pk in pair}


@login_required
@require_POST
@transaction.atomic
def change(request, pk):
    user = request.user
    limited = ratelimit.hit(request, 'follow')
    if limited:
        return HttpResponse(limited, status=429)
    target = get_object_or_404(User, pk=pk)
    if request.studio:
        from .identity import manager
        studio = manager(request)
        mode = request.POST.get("action")
        if mode == "unsubscribe" and request.POST.get("confirm") == "yes":
            studio.subscriptions.remove(target)
        elif (mode == "subscribe" and target.is_active
              and not blocked_ids(user, [pk])
              and not studio.blockers.filter(user=target).exists()):
            studio.subscriptions.add(target)
        else:
            return HttpResponse(status=403)
        return redirect("user_profile", username=target.username)
    if user == target:
        return HttpResponse(status=400)
    lock_pair(user, target)
    links = Subscription.objects
    mode = request.POST.get("action")
    if mode == "unsubscribe" and request.POST.get("confirm") == "yes":
        links.filter(follower=user, author=target).delete()
    elif mode == "subscribe":
        if (blocked_ids(user, [pk]) or not target.is_active
                or Mute.active().filter(user=user).exists()):
            return HttpResponse(status=403)
        _, created = links.get_or_create(follower=user, author=target)
        if created:
            notify(pk, "follow", user)
    else:
        return HttpResponse(status=400)
    path = request.POST.get("next", "")
    if path.startswith("/") and not path.startswith("//"):
        from django.utils.http import url_has_allowed_host_and_scheme

        if url_has_allowed_host_and_scheme(path, allowed_hosts=set()):
            return redirect(path)
    return redirect("user_profile", username=target.username)


def actions(viewer, people):
    if not viewer.is_authenticated:
        return {}
    ids = [p.pk for p in people if p != viewer and p.is_active]
    if not ids:
        return {}
    blocked = blocked_ids(viewer, ids)
    following = set(viewer.subscriptions.filter(
        author_id__in=ids,
    ).values_list("author_id", flat=True))
    muted = Mute.active().filter(user=viewer).exists()
    return {
        pk: "unsubscribe" if pk in following else "subscribe"
        for pk in ids if pk not in blocked and (not muted or pk in following)
    }


def action(viewer, author):
    if author:
        return actions(viewer, [author]).get(author.pk)


def profile(request, owner, tab):
    from .views import _get_user_avatar_url

    context = {
        "profile_action": action(request.user, owner),
        "followers_count": owner.subscribers.count(),
        "following_count": owner.subscriptions.count(),
    }
    if tab != "subscriptions":
        return context
    outgoing = request.GET.get("list") == "following"
    links = owner.subscriptions if outgoing else owner.subscribers
    field = "author" if outgoing else "follower"
    rows = links.select_related(field + "__preference").order_by("-pk")
    page = Paginator(rows, 20).get_page(request.GET.get("page"))
    people = [getattr(row, field) for row in page]
    buttons = actions(request.user, people)
    default = _get_user_avatar_url(None)
    context.update(
        outgoing=outgoing, people_page=page,
        people=[
            (person, _get_user_avatar_url(person, default),
             buttons.get(person.pk)) for person in people
        ],
    )
    return context
