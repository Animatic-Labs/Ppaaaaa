import os
from urllib.parse import urlsplit

from django import template
from django.conf import settings

from cartoons import leaves

register = template.Library()


@register.simple_tag
def shop_details():
    data = {
        key: str(getattr(settings, "LEAF_SELLER_" + key.upper(), "")).strip()
        for key in ("name", "inn", "city", "phone")
    }
    data["email"] = "ppaaaaa@ppaaaaa.ru"
    data["ready"] = all(data.values())
    data["direct"] = (
        os.getenv("LEAF_PAY") == "live" and leaves.payments())
    data["discord"] = leaves.discord_ready()
    link = getattr(settings, "LEAF_BOOSTY_PURCHASE_URL", "")
    if data["ready"] and link.startswith("https://boosty.to/ppaaaaa/"):
        path = urlsplit(link).path
        if path != "/ppaaaaa/" and ".." not in path:
            data["purchase"] = link
    return data
