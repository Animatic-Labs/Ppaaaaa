"""Promotion page, purchase and moderation endpoints."""
import re
import uuid
from urllib.parse import urlsplit

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.core.paginator import Paginator
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from . import leaves, trump
from .models import Cartoon, Mute, TrumpBid


class BidForm(forms.Form):
    amount = forms.IntegerField(
        label="Ставка (листики)", min_value=1, max_value=trump.MAX_BID,
        widget=forms.NumberInput(attrs={"class": "form-control"}),
    )
    cartoon = forms.CharField(
        label="Адрес мульта", max_length=500,
        widget=forms.TextInput(attrs={
            "class": "form-control", "placeholder": "/cartoon/123/",
        }),
    )
    key = forms.UUIDField(widget=forms.HiddenInput)

    def __init__(self, *args, host, **kwargs):
        super().__init__(*args, **kwargs)
        self.host = host

    def clean_cartoon(self):
        raw = self.cleaned_data["cartoon"].strip()
        try:
            url = urlsplit(raw)
            if url.netloc and (
                url.scheme not in ("http", "https")
                or url.netloc.lower() != self.host.lower()
            ):
                raise ValueError
            if url.scheme and not url.netloc:
                raise ValueError
            match = re.fullmatch(r"/cartoon/([0-9]{1,19})/?", url.path)
            value = match.group(1) if match else raw
            if not re.fullmatch(r"[0-9]{1,19}", value):
                raise ValueError
            pk = int(value)
            if not 0 < pk <= 2**63 - 1:
                raise ValueError
            return pk
        except ValueError:
            raise forms.ValidationError("Укажите адрес мульта на этом сайте.")


@never_cache
@require_http_methods(["GET", "POST"])
def place(request):
    single = request.GET.get("slot") == "1"
    eligible = Cartoon.objects.visible()
    if single:
        eligible = eligible.filter(frame_count=1)
    if request.method == "POST":
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        form = BidForm(request.POST, host=request.get_host())
        if form.is_valid():
            try:
                if request.studio:
                    from .identity import budget
                    result = budget(
                        request, "promote", form.cleaned_data["cartoon"],
                        amount=form.cleaned_data["amount"], single=single,
                    )
                    messages.success(request, result)
                    return _redirect_slot(single)
                trump.purchase(
                    request.user, form.cleaned_data["cartoon"],
                    form.cleaned_data["amount"], form.cleaned_data["key"],
                    single=single,
                )
            except (ValueError, Cartoon.DoesNotExist) as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, "Козырное место приобретено.")
                return _redirect_slot(single)
    now = timezone.now()
    current = trump.active(now, single=single)
    price = trump.minimum(current)
    selected = None
    if request.method == "GET":
        raw = request.GET.get("cartoon", "")
        if (re.fullmatch(r"[0-9]{1,19}", raw)
                and 0 < int(raw) <= 2**63 - 1):
            selected = eligible.filter(pk=int(raw)).only(
                "pk", "title",
            ).first()
        form = BidForm(host=request.get_host(), initial={
            "amount": price, "key": uuid.uuid4(),
            "cartoon": reverse("detail", args=[selected.pk])
            if selected else "",
        })
    form.fields["amount"].widget.attrs["min"] = price
    history = TrumpBid.objects.filter(single=single).order_by("-pk")
    if request.user.is_staff:
        history = history.select_related("buyer", "removed_by")
    else:
        history = history.exclude(
            cartoon__author_id__in=Mute.active().values("user_id"),
        ).defer(
            "buyer", "removed_by", "payment", "request_key",
        )
    page = Paginator(history, 20).get_page(request.GET.get("page"))
    show_current = current and eligible.filter(
        pk=current.cartoon_id,
    ).exists()
    own = Cartoon.objects.none()
    balance = 0
    if request.user.is_authenticated:
        own = (eligible.filter(studio=request.studio)
               if request.studio else
               eligible.filter(author=request.user, studio=None))
        own = own.only(
            "pk", "title",
        ).order_by("-created_at", "-pk")
        balance = (request.studio.balance() if request.studio
                   else leaves.balance(request.user))
    own_page = Paginator(own, 12).get_page(request.GET.get("own_page"))
    return render(request, "cartoons/trump_place.html", {
        "single": single, "show_current": show_current,
        "form": form, "current": current, "minimum": price,
        "maximum": trump.MAX_BID, "balance": balance,
        "page": page, "own_page": own_page, "selected": selected,
        "now": now,
    })


@never_cache
@login_required
@require_POST
def remove(request, pk):
    single = request.GET.get("slot") == "1"
    if not request.user.is_staff:
        return HttpResponseForbidden()
    try:
        trump.remove(request.user, pk, single=single)
    except trump.BidError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Мульт снят с козырного места.")
    return _redirect_slot(single)


def _redirect_slot(single):
    return redirect(reverse("trump_place") + ("?slot=1" if single else ""))
