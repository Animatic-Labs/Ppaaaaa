from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.http import require_POST

from .notifications import notify
from . import leaves
from .daily_themes import day_at
from .models import Cartoon, Medal, UserPreference

PRICE = 1000


def price(pref, today):
    if pref and pref.fan_allowed and pref.free_medal_day != today:
        return 0
    return PRICE


def medal_context(user, cartoon, avatar):
    medals = list(cartoon.medals.select_related(
        "giver__preference",
    ).order_by("-pk"))
    fallback = avatar(None) if medals else None
    for medal in medals:
        if medal.studio_id:
            medal.avatar = medal.studio.avatar_url
            continue
        pref = getattr(medal.giver, "preference", None)
        medal.avatar = (
            avatar(medal.giver) if pref and pref.avatar_gif else fallback
        )
    can_give = (
        user.is_authenticated and user.pk != cartoon.author_id
        and not any(m.giver_id == user.pk for m in medals)
    )
    return {
        "medals": medals,
        "can_give": can_give,
        "medal_price": price(
            getattr(user, "preference", None), day_at(timezone.now()),
        ),
        "medal_value": PRICE,
    }


@login_required
@require_POST
@transaction.atomic
def give(request, pk):
    user = request.user
    if request.studio:
        from .identity import budget
        try:
            with transaction.atomic():
                if request.POST.get("price") != str(PRICE):
                    raise ValueError("Подтвердите стоимость медали.")
                result = budget(request, "medal", pk)
            messages.success(request, result)
        except (ValueError, Cartoon.DoesNotExist) as exc:
            messages.error(request, str(exc))
        return redirect("detail", pk=pk)
    cartoon = get_object_or_404(Cartoon.objects.select_for_update(), pk=pk)
    User.objects.select_for_update().get(pk=user.pk)
    pref = UserPreference.objects.select_for_update().filter(user=user).first()
    today = day_at(timezone.now())
    cost = price(pref, today)
    if cartoon.author_id == user.pk:
        messages.error(request, "Свой мульт наградить нельзя.")
    elif cartoon.medals.filter(giver=user).exists():
        messages.error(request, "Вы уже наградили этот мульт.")
    elif request.POST.get("price") != str(cost):
        messages.error(request, "Цена изменилась. Подтвердите её заново.")
    elif not leaves.transfer(
        user, -cost, "medal", "Медаль за " + cartoon.title, cartoon=cartoon,
        actor_user=None if cartoon.studio_id else cartoon.author,
        actor=(cartoon.studio.name if cartoon.studio_id else
               cartoon.author.username if cartoon.author else ""),
    ):
        messages.error(request, "Недостаточно листиков для медали.")
    else:
        if not cost:
            pref.free_medal_day = today
            pref.save(update_fields=["free_medal_day"])
        Medal.objects.create(cartoon=cartoon, giver=user)
        notify(cartoon.author_id, "medal", user, cartoon=cartoon)
    return redirect("detail", pk=pk)


@login_required
@require_POST
@transaction.atomic
def redeem(request, pk, medal_id):
    if request.studio:
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied
    cartoon = get_object_or_404(
        Cartoon.objects.select_for_update(), pk=pk, author=request.user,
    )
    medal = get_object_or_404(
        Medal.objects.select_for_update(), cartoon=cartoon, pk=medal_id,
        studio__isnull=True,
    )
    medal.delete()
    leaves.transfer(
        request.user, PRICE, "medal_reward", "За медаль: " + cartoon.title,
        cartoon=cartoon, actor_user=medal.giver,
        actor=medal.giver.username if medal.giver else "",
    )
    messages.success(request, f"За медаль начислено {PRICE} листиков.")
    return redirect("detail", pk=pk)


def prepare_stacks(items):
    from django.db.models import Count

    counts = dict(Medal.objects.filter(
        cartoon_id__in=[item.pk for item in items],
    ).values_list("cartoon_id").annotate(total=Count("pk")))
    for item in items:
        item.medal_stack = range(min(5, counts.get(item.pk, 0)))
