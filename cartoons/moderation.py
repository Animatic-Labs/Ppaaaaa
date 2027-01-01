from datetime import timedelta

from django import forms
from django.contrib.auth.models import User
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import two_factor
from .notifications import notify
from .models import Comment, Mute


class MuteForm(forms.Form):
    reason = forms.ChoiceField(
        label="Причина",
        choices=[("", "Выберите причину")] + [
            (value, value) for value in ("Мат", "Оскорбления", "Спам", "Флуд")
        ],
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    duration = forms.IntegerField(
        label="Срок", min_value=1, initial=1, required=False,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    unit = forms.TypedChoiceField(
        label="Единица времени", coerce=int,
        choices=[(1, "Минуты"), (60, "Часы"), (1440, "Дни"), (0, "Бессрочно")],
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def clean(self):
        data = super().clean()
        unit = data.get("unit")
        if unit:
            if not data.get("duration"):
                raise forms.ValidationError("Укажите срок от одной минуты.")
            try:
                delta = timedelta(minutes=unit * data["duration"])
                data["expires_at"] = timezone.now() + delta
            except OverflowError:
                raise forms.ValidationError("Слишком большой срок.")
        return data


@never_cache
@require_http_methods(["GET", "POST"])
@transaction.atomic
def mute(request, user_id=None, comment_id=None):
    from .security_events import record

    if not request.user.is_staff:
        raise PermissionDenied
    if not 0 < (comment_id if comment_id is not None else user_id) < 2**63:
        raise Http404
    comment = None
    if comment_id is not None:
        user_id = get_object_or_404(
            Comment.objects.only("author_id"), pk=comment_id,
            is_deleted=False, author__isnull=False,
        ).author_id
    target = get_object_or_404(User.objects.select_for_update(), pk=user_id)
    if target.is_staff:
        raise PermissionDenied
    if comment_id is not None:
        comment = get_object_or_404(
            Comment.objects.select_for_update(), pk=comment_id,
            is_deleted=False, author=target,
        )
    current = Mute.active().filter(user=target).first()
    form = MuteForm(request.POST if request.method == "POST" else None)
    if request.method == "POST":
        if request.POST.get("action") == "remove" and not comment:
            removed, _ = Mute.objects.filter(user=target).delete()
            if removed:
                record("unmute", target)
            return redirect("user_profile", username=target.username)
        if form.is_valid() and not two_factor.action_allowed(request):
            form.add_error(None, two_factor.ERROR)
        if form.is_valid():
            Mute.objects.update_or_create(user=target, defaults={
                "reason": form.cleaned_data["reason"],
                "expires_at": form.cleaned_data.get("expires_at"),
                "moderator": request.user,
            })
            record("mute_changed" if current else "mute", target)
            notify(
                target.pk, "mute", message=form.cleaned_data["reason"],
                until=form.cleaned_data.get("expires_at"),
            )
            if comment:
                comment.text = ""
                comment.is_deleted = True
                comment.save(update_fields=["text", "is_deleted"])
                record("comment_deleted", target="comment", pk=comment.pk)
            return redirect("user_profile", username=target.username)
    return render(request, "cartoons/mute.html", {
        "target": target, "comment": comment, "current": current, "form": form,
    })
