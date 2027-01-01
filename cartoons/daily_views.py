"""Public contest pages and private moderation queue."""
import uuid
from datetime import timedelta

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_http_methods

from . import daily_themes as daily, ratelimit
from .leaves import balance
from .models import Cartoon, DailyEntry, DailyTheme


class DonationForm(forms.Form):
    amount = forms.IntegerField(
        label="Количество листиков", min_value=1,
        max_value=daily.MAX_DONATION,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    key = forms.UUIDField(widget=forms.HiddenInput)


class ProposalForm(DonationForm):
    title = forms.CharField(
        label="Тема", max_length=180,
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )
    amount = forms.IntegerField(
        label="Взнос (листики)", min_value=0,
        max_value=daily.MAX_DONATION, initial=0,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    field_order = ["title", "amount", "key"]


def paginate(request, qs, size=20):
    return Paginator(qs, size).get_page(request.GET.get("page"))


def phase(theme):
    if theme.settled_at:
        return "finished"
    today = daily.day_at(timezone.now())
    if theme.day == today:
        return "drawing"
    if today == theme.day + timedelta(days=1):
        return "voting"
    return "closing"


@never_cache
def archive(request):
    themes = DailyTheme.objects.filter(status=DailyTheme.SELECTED)
    return render(request, "cartoons/daily_archive.html", {
        "page": paginate(request, themes.order_by("-day")),
        "today_theme": daily.current(),
    })


@never_cache
def detail(request, pk):
    theme = get_object_or_404(DailyTheme, pk=pk, status=DailyTheme.SELECTED)
    entries = theme.entries.filter(
        excluded=False, cartoon__in=Cartoon.objects.visible(),
    ).select_related("cartoon__author__preference").annotate(
        view_count=Count("cartoon__unique_views", distinct=True),
    ).order_by("submitted", "pk")
    state = phase(theme)
    page = paginate(request, entries, 24)
    end = daily.start_of(theme.day + timedelta(days=2))
    for entry in page:
        entry.cartoon.unique_views_count = entry.view_count
        if not theme.settled_at:
            entry.current_votes = daily.eligible_votes(entry, end)
    return render(request, "cartoons/daily_detail.html", {
        "theme": theme, "phase": state,
        "page": page,
        "voting_day": theme.day + timedelta(days=1),
    })


def form_page(request, template, form_class, action, **context):
    form = form_class(request.POST if request.method == "POST" else None,
                      initial={"key": uuid.uuid4()})
    status = 200
    if request.method == "POST":
        limited = ratelimit.hit(request, "daily_theme")
        if limited:
            return HttpResponse(limited, status=429)
        if form.is_valid():
            try:
                return action(**form.cleaned_data)
            except daily.ContestError as exc:
                form.add_error(None, str(exc))
        status = 400
    return render(request, template, {
        "form": form, "balance": balance(request.user), **context,
    }, status=status)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def propose(request):
    def create(title, amount, key):
        daily.propose(request.user, title, amount, key)
        messages.success(request, "Тема отправлена на проверку.")
        return redirect("daily_pool")
    return form_page(
        request, "cartoons/daily_propose.html", ProposalForm, create,
        base_fund=daily.base_fund(),
    )


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def boost(request, pk):
    theme = get_object_or_404(DailyTheme, pk=pk, status=DailyTheme.SELECTED)
    if phase(theme) != "drawing":
        return HttpResponse("Приём взносов завершён.", status=400)

    def increase(amount, key):
        daily.boost(request.user, pk, amount, key)
        messages.success(request, "Призовой фонд повышен.")
        return redirect("daily_detail", pk=pk)

    return form_page(request, "cartoons/daily_boost.html", DonationForm,
                     increase, theme=theme)


@never_cache
@login_required
def pool(request):
    themes = DailyTheme.objects.exclude(status=DailyTheme.SELECTED)
    if request.user.is_staff:
        themes = themes.exclude(status=DailyTheme.REJECTED)
    else:
        themes = themes.filter(proposer=request.user)
    state = request.GET.get("status")
    if state in (DailyTheme.PENDING, DailyTheme.APPROVED):
        themes = themes.filter(status=state)
    return render(request, "cartoons/daily_pool.html", {
        "page": paginate(request, themes.select_related("proposer").order_by(
            "created", "pk",
        )), "state": state,
    })


@never_cache
@login_required
@require_POST
def review(request, pk):
    if not request.user.is_staff:
        return HttpResponseForbidden()
    get_object_or_404(DailyTheme, pk=pk)
    try:
        daily.review(pk, request.POST.get("action"))
    except daily.ContestError as exc:
        messages.error(request, str(exc))
    return redirect("daily_pool")


@never_cache
@login_required
@require_POST
def submit(request, pk):
    limited = ratelimit.hit(request, "daily_submit")
    if limited:
        messages.error(request, limited)
        return redirect("detail", pk=pk)
    get_object_or_404(Cartoon, pk=pk, author=request.user)
    try:
        daily.submit(request.user, pk, int(request.POST.get("theme", "")))
    except (ValueError, Cartoon.DoesNotExist) as exc:
        message = (str(exc) if isinstance(exc, daily.ContestError)
                   else "Тема дня не найдена.")
        messages.error(request, message)
    else:
        messages.success(request, "Мульт отправлен на тему дня.")
    return redirect("detail", pk=pk)


@never_cache
@login_required
@require_POST
def exclude(request, pk):
    if not request.user.is_staff:
        return HttpResponseForbidden()
    entry = get_object_or_404(DailyEntry, pk=pk)
    try:
        daily.exclude(pk)
    except daily.ContestError as exc:
        messages.error(request, str(exc))
    return redirect("daily_detail", pk=entry.theme_id)
