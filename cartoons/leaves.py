import hashlib
import json
import re
import os
import secrets
import uuid
from calendar import monthrange
from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlencode, urlsplit

import requests
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.http import (
    HttpResponse, HttpResponseBadRequest, HttpResponseForbidden,
)
from django.shortcuts import redirect, render
from django.urls import path
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.views.generic import TemplateView

from . import ratelimit, rewards
from .models import FanLink, LeafEntry, LeafOrder, UserPreference

PAY = "https://api.yookassa.ru/v3/payments"
DISCORD = "https://discord.com/api/v10"
PRICE = 5000


def balance(user):
    entries = LeafEntry.objects.filter(owner=user)
    return entries.aggregate(total=Sum("amount"))["total"] or 0


@transaction.atomic
def transfer(user, amount, kind, reason, **fields):
    User.objects.select_for_update().get(pk=user.pk)
    if amount < 0 and balance(user) + amount < 0:
        return False
    return LeafEntry.objects.create(
        owner=user, amount=amount, kind=kind, reason=reason, **fields)


def sound_error(user):
    if not user.is_authenticated:
        return ("Войдите, чтобы опубликовать мульт с озвучкой "
                f"за {PRICE} листиков.")
    return ("Недостаточно листиков. Для публикации с озвучкой "
            f"нужно {PRICE} листиков.")


def settle_sound(item, sound):
    if sound and not item.sound:
        if not item.author_id:
            return False
        charge = transfer(
            item.author, -PRICE, "sound", "Озвучка " + item.title)
        if charge:
            item.sound_paid = True
        return charge
    elif not sound and item.sound_paid:
        item.sound_paid = False
        if item.author_id:
            return transfer(
                item.author, PRICE, "refund", "Возврат за " + item.title)
    return None


@never_cache
def treasury(request):
    if request.method == "POST":
        if not request.user.is_superuser:
            return HttpResponseForbidden()
        form = request.POST
        reason = form.get("reason", "").strip()
        name = form.get("recipient", "").strip()
        try:
            amount = int(form.get("amount", ""))
            key = str(uuid.UUID(form.get("key", "")))
            if not 0 < abs(amount) <= 10**12 or not 1 <= len(reason) <= 200:
                raise ValueError
            fields = dict(
                actor=request.user.username, actor_user=request.user, key=key,
            )
            if form.get("action") == "issue" and not name:
                LeafEntry.objects.create(
                    kind="issue", amount=amount, reason=reason, **fields)
            elif name and form.get("action") == "award":
                user = User.objects.get(username=name)
                if not transfer(user, amount, "award", reason,
                                recipient=user.username, **fields):
                    messages.error(request, "Недостаточно листиков")
            else:
                raise ValueError
        except (ValueError, User.DoesNotExist, IntegrityError):
            return HttpResponseBadRequest("Проверьте данные формы")
        return redirect("treasury")
    entries = LeafEntry.objects
    issued = entries.filter(kind="issue").aggregate(n=Sum("amount"))["n"] or 0
    held = entries.filter(owner__isnull=False).aggregate(
        n=Sum("amount"))["n"] or 0
    entries = entries.exclude(
        kind__in=["gift_in", "gift_out"],
    ).select_related(
        "owner__preference", "actor_user", "cartoon__author",
    ).only(
        "kind", "created", "amount", "actor", "recipient", "reason",
        "actor_user__username", "cartoon__author__username",
        "owner__username", "owner__preference", "cartoon__title",
    )
    from .daily_themes import reserved
    escrow = reserved()
    return render(request, "leaves.html", {
        "public": True, "issued": issued, "held": held, "cash": issued - held,
        "daily_reserved": escrow, "available": issued - held - escrow,
        "key": uuid.uuid4(), "page": history(request, entries),
    })


def history(request, entries):
    return Paginator(entries.order_by("-id"), 40).get_page(
        request.GET.get("page"))


def config(name, default=None):
    key = "LEAF_BOT_TOKEN" if name == "LEAF_BOT" else name
    return getattr(settings, key, os.getenv(name, default))


def provider():
    return config("LEAF_PROVIDER", "yookassa")


def payments():
    if provider() == "robokassa":
        return robo_ready()
    if provider() != "yookassa":
        return False
    return yoo_ready()


def yoo_ready():
    return all(config("LEAF_" + name) for name in (
        "SHOP", "SECRET", "RETURN")) and config("LEAF_PAY") in (
            "test", "live")


def discord_ready():
    return all(config("LEAF_" + name) for name in (
        "CLIENT", "CLIENT_SECRET", "CALLBACK", "GUILD", "ROLES", "BOT"))


@never_cache
@login_required
def wallet(request):
    if request.method == "GET" and "order" in request.GET:
        return payment_return(request)
    query = request.GET.get("find", "").replace("\x00", "").strip()[:150]
    matches = rewards.candidates(request.user).filter(
        username__icontains=query,
    ).order_by("username")[:10] if query else []
    entries = LeafEntry.objects.filter(owner=request.user).select_related(
        "cartoon__author", "owner", "actor_user",
    ).only(
        "kind", "created", "amount", "actor", "recipient", "reason",
        "actor_user__username", "cartoon__author__username",
        "owner__username", "cartoon__title",
    )
    return render(request, "leaves.html", {
        "page": history(request, entries),
        "find": query, "matches": matches,
        "robo": provider() == "robokassa",
        "payments": payments() and (
            config("LEAF_PAY") == "live" or request.user.is_superuser),
        "test_mode": config("LEAF_PAY") == "test",
        "discord": discord_ready(),
        "link": FanLink.objects.filter(owner=request.user).first(),
        "key": uuid.uuid4(),
    })


def payment_api(method, suffix="", **kwargs):
    response = requests.request(
        method, PAY + suffix, timeout=10, allow_redirects=False,
        auth=(config("LEAF_SHOP"), config("LEAF_SECRET")), **kwargs)
    response.raise_for_status()
    return response.json()


def rubles(order):
    return f"{order.amount // 100}.{order.amount % 100:02d}"


@login_required
@require_POST
def buy(request):
    if ratelimit.hit(request, "leaf_api"):
        return HttpResponse(status=429)
    if not payments() or (config("LEAF_PAY") == "test"
                          and not request.user.is_superuser):
        return HttpResponseForbidden()
    try:
        amount = int(request.POST.get("amount", ""))
        key = uuid.UUID(request.POST.get("key", ""))
        if not 1000 <= amount <= 10000000:
            raise ValueError
    except ValueError:
        return HttpResponseBadRequest()
    order, created = LeafOrder.objects.get_or_create(
        pk=key, defaults={"owner": request.user, "amount": amount})
    if not created:
        return redirect("wallet")
    if provider() == "robokassa":
        return robo_checkout(order)
    try:
        data = payment_api("POST", headers={"Idempotence-Key": str(key)},
                           json={
            "amount": {"value": rubles(order), "currency": "RUB"},
            "capture": True, "description": f"Листики ({amount})",
            "metadata": {"order": str(key)},
            "confirmation": {"type": "redirect",
                             "return_url": return_url(order)},
        })
        url = data["confirmation"]["confirmation_url"]
        if not url.startswith("https://"):
            raise ValueError
        order.payment = str(uuid.UUID(data["id"]))
        order.state = "pending"
        order.save()
        return redirect(url)
    except (requests.RequestException, ValueError, KeyError):
        messages.error(request, "Не удалось открыть оплату")
        return redirect("wallet")


def return_url(order):
    target = urlsplit(config("LEAF_RETURN"))
    return target._replace(query=urlencode({"order": str(order.pk)}),
                           fragment="").geturl()


API_ERRORS = (requests.RequestException, ValueError, KeyError, TypeError)


def payment_return(request):
    try:
        key = uuid.UUID(request.GET["order"])
    except ValueError:
        return redirect("wallet")
    order = LeafOrder.objects.filter(pk=key, owner=request.user).first()
    if not order:
        return redirect("wallet")
    if (order.state == "pending" and payments()
            and not ratelimit.hit(request, "leaf_api")):
        try:
            check_order(order)
        except API_ERRORS:
            pass
        order.refresh_from_db(fields=["state"])
    if order.state == "paid":
        messages.success(request, f"Начислено {order.amount} листиков.")
    elif order.state == "canceled":
        messages.info(request, "Платёж отменён. Листики не начислены.")
    else:
        messages.info(request, "Ждём подтверждения оплаты. "
                      "Обновите кошелёк через несколько минут.")
    return redirect("wallet")


@csrf_exempt
@require_POST
def payment_notification(request):
    if not yoo_ready():
        return HttpResponse(status=503)
    if request.content_type != "application/json":
        return HttpResponse(status=415)
    raw = request.read(65537)
    if len(raw) > 65536:
        return HttpResponse(status=413)
    try:
        notice = json.loads(raw)
        if notice["type"] != "notification" or notice["event"] not in (
                "payment.succeeded", "payment.canceled"):
            return HttpResponseBadRequest()
        payment = str(uuid.UUID(str(notice["object"]["id"])))
    except (ValueError, KeyError, TypeError, RecursionError):
        return HttpResponseBadRequest()
    order = LeafOrder.objects.filter(
        payment=payment, state="pending", owner__isnull=False,
    ).first()
    if not order:
        return HttpResponse()
    # Only the authenticated API response can change an order.
    if not cache.add("leaf-notice-" + payment, 1, timeout=5):
        return HttpResponse(status=503)
    try:
        check_order(order)
    except API_ERRORS:
        return HttpResponse(status=503)
    order.refresh_from_db(fields=["state"])
    return HttpResponse(status=503 if order.state == "pending" else 200)


def check_order(order):
    if order.state != "pending" or not order.payment or not order.owner_id:
        return
    if order.payment.startswith("rk:") or not yoo_ready():
        return
    data = payment_api("GET", "/" + order.payment)
    if not (data["id"] == order.payment
            and data["test"] is (config("LEAF_PAY") == "test")
            and data["recipient"]["account_id"] == config("LEAF_SHOP")
            and data["metadata"]["order"] == str(order.pk)
            and data["amount"]["value"] == rubles(order)
            and data["amount"]["currency"] == "RUB"):
        return
    if data["status"] == "canceled":
        LeafOrder.objects.filter(pk=order.pk, state="pending").update(
            state="canceled")
        return
    if not (data["status"] == "succeeded" and data["paid"] is True
            and ("refunded_amount" not in data
                 or data["refunded_amount"]["value"] == "0.00")):
        return
    credit_order(order)


def credit_order(order):
    with transaction.atomic():
        changed = LeafOrder.objects.filter(
            pk=order.pk, state="pending", owner__isnull=False,
        ).update(state="paid")
        if changed:
            transfer(order.owner, order.amount, "buy", f"Заказ {order.pk}",
                     key="pay-" + order.payment)


def robo_ready():
    first = config("LEAF_ROBO_PASS1")
    second = config("LEAF_ROBO_PASS2")
    return bool(config("LEAF_PAY") == "test"
                and config("LEAF_ROBO_LOGIN")
                and first and second and first != second)


def signature(*fields):
    return hashlib.sha256(":".join(fields).encode()).hexdigest()


def robo_checkout(order):
    login = config("LEAF_ROBO_LOGIN")
    amount = rubles(order)
    invoice = str(secrets.randbelow(900000000) + 100000000)
    order.payment = "rk:test:" + invoice
    order.state = "pending"
    try:
        order.save(update_fields=["payment", "state"])
    except IntegrityError:
        return HttpResponse(status=503)
    query = urlencode({
        "MerchantLogin": login, "OutSum": amount, "InvId": invoice,
        "IsTest": "1", "Description": f"Листики ({order.amount})",
        "SignatureValue": signature(
            login, amount, invoice, config("LEAF_ROBO_PASS1")),
    })
    return redirect("https://auth.robokassa.ru/Merchant/Index.aspx?" + query)


def robo_order(data, password):
    if not robo_ready():
        return None
    values = {}
    for key, value in data.lists():
        name = key.lower()
        if name.startswith("shp_") or name in values or len(value) != 1:
            return None
        values[name] = value[0]
    invoice = values.get("invid", "")
    amount = values.get("outsum", "")
    digest = values.get("signaturevalue", "")
    if not (re.fullmatch(r"[0-9]{9}", invoice)
            and re.fullmatch(r"[0-9]{1,6}(?:[.][0-9]{1,12})?", amount)
            and re.fullmatch(r"[a-fA-F0-9]{64}", digest)
            and secrets.compare_digest(
                signature(amount, invoice, config(password)),
                digest.lower())):
        return None
    order = LeafOrder.objects.filter(
        payment="rk:test:" + invoice, owner__isnull=False,
        state__in=["pending", "paid"]).first()
    if order and Decimal(amount) == Decimal(rubles(order)):
        return order


@csrf_exempt
@never_cache
def robo_result(request):
    if request.method not in ("GET", "POST"):
        return HttpResponse(status=405)
    data = request.POST if request.method == "POST" else request.GET
    order = robo_order(data, "LEAF_ROBO_PASS2")
    if not order:
        return HttpResponseBadRequest()
    credit_order(order)
    return HttpResponse("OK" + order.payment.split(":")[-1],
                        content_type="text/plain")


@never_cache
@login_required
def robo_success(request):
    # Local sandbox only. A remote ResultURL cannot reach loopback.
    order = robo_order(request.GET, "LEAF_ROBO_PASS1")
    if (not order or order.owner_id != request.user.pk
            or not request.user.is_superuser):
        return HttpResponseForbidden()
    credit_order(order)
    messages.success(request, f"Начислено {order.amount} листиков.")
    return redirect("wallet")


@login_required
def robo_fail(request):
    messages.info(request, "Оплата не завершена.")
    return redirect("wallet")


def check_fan(link):
    guild = config("LEAF_GUILD")
    response = requests.get(
        f"{DISCORD}/guilds/{guild}/members/{link.discord}",
        headers={"Authorization": "Bot " + config("LEAF_BOT")},
        timeout=10, allow_redirects=False)
    active = False
    if response.status_code != 404:
        response.raise_for_status()
        roles = config("LEAF_ROLES").split(",")
        active = bool(set(roles).intersection(response.json()["roles"]))
    now = timezone.now()
    today = timezone.localdate(now)
    with transaction.atomic():
        link = FanLink.objects.select_for_update().get(pk=link.pk)
        if not link.owner_id:
            return
        pref, _ = UserPreference.objects.get_or_create(user=link.owner)
        pref.fan_until = now + timedelta(hours=2) if active else None
        pref.save(update_fields=["fan_until"])
        if not active:
            return
        if not link.started:
            link.started = today
        end = monthrange(today.year, today.month)[1]
        due = today.replace(day=min(end, link.started.day))
        if due <= today and (not link.last or link.last < due):
            transfer(link.owner, 1000, "fan", "Подписка Фанат",
                     key=f"fan-{link.pk}-{due}")
            link.last = due
        link.save()


@login_required
@require_POST
def connect(request):
    if ratelimit.hit(request, "leaf_api"):
        return HttpResponse(status=429)
    if not discord_ready():
        return HttpResponseForbidden()
    state = secrets.token_urlsafe(32)
    request.session["leaf_state"] = [state, request.user.pk]
    return redirect("https://discord.com/oauth2/authorize?" + urlencode({
        "client_id": config("LEAF_CLIENT"), "scope": "identify",
        "redirect_uri": config("LEAF_CALLBACK"), "state": state,
        "response_type": "code",
    }))


@login_required
def callback(request):
    if not discord_ready() or request.session.pop("leaf_state", None) != [
            request.GET.get("state"), request.user.pk]:
        return HttpResponseForbidden()
    try:
        token = requests.post(DISCORD + "/oauth2/token", data={
            "client_id": config("LEAF_CLIENT"),
            "client_secret": config("LEAF_CLIENT_SECRET"),
            "grant_type": "authorization_code",
            "redirect_uri": config("LEAF_CALLBACK"),
            "code": request.GET["code"],
        }, timeout=10, allow_redirects=False)
        token.raise_for_status()
        bearer = token.json()["access_token"]
        me = requests.get(DISCORD + "/users/@me", headers={
            "Authorization": "Bearer " + bearer,
        }, timeout=10, allow_redirects=False)
        me.raise_for_status()
        identity = me.json()["id"]
        link, _ = FanLink.objects.get_or_create(
            owner=request.user, discord=identity)
        check_fan(link)
    except (IntegrityError, KeyError, ValueError, requests.RequestException):
        messages.error(request, "Не удалось подтвердить привязку Discord")
    return redirect("wallet")


def public_page(name, title):
    view = TemplateView.as_view(
        template_name=f"shop/{name}.html", extra_context={"title": title})
    return path(f"{name}/", view, name=f"leaf_{name}")


urlpatterns = [
    public_page("services", "Услуги и цены"),
    public_page("offer", "Публичная оферта"),
    public_page("refunds", "Отказ и возврат"),
    public_page("contacts", "Контакты и реквизиты"),
    path("gift/", rewards.gift, name="leaf_gift"),
    path("share/<int:pk>/", rewards.confirm_share, name="leaf_share"),
    path("", wallet, name="wallet"),
    path("treasury/", treasury, name="treasury"),
    path("buy/", buy, name="leaf_buy"),
    path("robokassa/result/", robo_result),
    path("robokassa/success/", robo_success),
    path("robokassa/fail/", robo_fail),
    path("yookassa/", payment_notification, name="leaf_notification"),
    path("connect/", connect, name="leaf_connect"),
    path("callback/", callback, name="leaf_callback"),
]
